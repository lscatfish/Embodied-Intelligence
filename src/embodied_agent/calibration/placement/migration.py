# SPDX-License-Identifier: Apache-2.0
"""人工六自由度 ΔT_mean 折算迁移（issue #331 切片 1，ADR 0013）。

ADR 0013 裁决 ΔT_mean 退出生产热路：其 XY 与工具推压向量同参数、roll/pitch 与
垂直度 ΔR 重复、yaw 与自动 yaw 重复。本模块把存量 ΔT_mean 一次性折算进各新 owner：

- 局部平移 XY → 工具推压向量增量（经参考姿态投影到放置朝向系 forward/left）；
- 局部平移 Z → 独立「放置高度偏移」标量（世界系，正 = 抬高）；
- 旋转 swing（roll/pitch）→ 右乘并入垂直度 ΔR 存储；
- 旋转 twist（局部 yaw）→ 共轭换算为世界系 yaw，并入单层共享学习 yaw。

折算在 rz=0 规范参考姿态下进行；因 rpy 约定 R = Rz(rz)·Ry·Rx，参考姿态只比任意
rz 的实际姿态少一个世界 Z 左乘，而朝向系投影与世界 Z 左乘对易，折算结果 rz 不变。

原子性（issue #1047，ADR 0013「迁移必须原子完成……防止标定失效链半路清掉迁移值」）
由迁移意图 journal 保证：三步落盘前先把全部终态折算目标（新 ΔR、按新指纹绑定的
迁移后经验、高度偏移、审计）连同步骤位图原子写入 journal；每步完成后更新位图，
全部完成后写审计并清除 journal。任一步之后崩溃，重启时 journal 存在即按终态
补完剩余步骤（覆盖写，不重算叠加）——步骤 1 落盘即翻转垂直度指纹、旧样本失效，
若无 journal 该崩溃态重启后会因 ΔT_mean 恒等短路而永久丢失尚未落盘的迁移值。
错误方向安全仍由指纹链兜底：指纹不匹配 = 不生效，任何中间态都不会错误施加。

一次性（issue #1046）：触发判据（当前指纹下存在活跃 ΔT_mean）无法区分「迁移前
存量」与「迁移后新采调试样本」——迁移后操作员经调试页（ADR 0013 后定位调试
工具）新采的样本同样满足判据，重启即被再次折算进生产通道形成棘轮。边界是
「已迁移代际」：迁移完成时把迁移后指纹随审计落盘，启动时当前指纹与代际一致
= 世界仍是迁移后世界，直接跳过；指纹变化则与代际不一致，走既有判据（旧代际
样本已按失效链自动作废）——代际标记与失效链、journal 原子性均正交。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from embodied_agent.atomic_io import write_json_verified
from embodied_agent.calibration.compensation.core import SharedYawEstimator, ToolPushEstimator
from embodied_agent.calibration.placement.correction import resolve_calibration_fingerprints
from robot_protocol.compensation_math import PlaceHeadingFrame, RigidCorrection, ToolPushCorrection
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import normalize_quaternion, quaternion_inverse, quaternion_multiply, rotate_vector

# 注：ExperienceState（compensation.store）只能函数级延迟 import——store 反向依赖
# placement.correction 触发本包 __init__，模块级 import 构成循环（compensation.core 无此环）

# 视为「无需迁移」的 ΔT_mean 量级下限（平移 1μm / 旋转 0.001°）
_IDENTITY_TRANSLATION_M = 1e-6
_IDENTITY_ANGLE_DEG = 1e-3

# 迁移意图 journal 的 schema 版本（结构变化时递增，旧 journal 启动即抛错人工介入）
_JOURNAL_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class PlacementMigrationPlan:
    """一份 ΔT_mean 的折算结果（各分量进入新 owner 的增量）。"""

    verticality_swing: RigidCorrection  # roll/pitch 右乘增量（并入 ΔR）
    world_yaw_deg: float  # twist 共轭换算的世界系 yaw（并入共享学习 yaw）
    tool_push: ToolPushCorrection  # 局部 XY 的朝向系投影（并入工具推压向量）
    height_offset_m: float  # 世界系 Z 偏移（独立标量）


def split_swing_twist(
    quaternion: tuple[float, float, float, float],
) -> tuple[tuple[float, float, float, float], float]:
    """把局部旋转拆为 swing（roll/pitch）与 twist（绕局部 z 的 yaw）。

    q = swing ⊗ twist：twist = normalize(qw, 0, 0, qz)，角度取 2·atan2(qz, qw)。
    """
    qw, qx, qy, qz = normalize_quaternion(quaternion)
    twist = normalize_quaternion((qw, 0.0, 0.0, qz))
    swing = quaternion_multiply(quaternion, quaternion_inverse(twist))
    return swing, math.degrees(2.0 * math.atan2(twist[3], twist[0]))


def plan_placement_migration(
    *,
    correction: RigidCorrection,
    base_quaternion: tuple[float, float, float, float],
) -> PlacementMigrationPlan:
    """把 ΔT_mean 折算到各新 owner。base_quaternion = ΔT 施加层的参考姿态（T0·ΔR，rz=0 规范形）。"""
    swing, twist_deg = split_swing_twist(correction.quaternion)
    # twist（局部 yaw）共轭换算为世界系旋转，取其世界 z 分量
    twist_quaternion = normalize_quaternion(
        (math.cos(math.radians(twist_deg) / 2.0), 0.0, 0.0, math.sin(math.radians(twist_deg) / 2.0))
    )
    world = normalize_quaternion(
        quaternion_multiply(base_quaternion, quaternion_multiply(twist_quaternion, quaternion_inverse(base_quaternion)))
    )
    world_yaw_deg = wrap_yaw_deviation_deg(math.degrees(2.0 * math.atan2(world[3], world[0])))
    # 局部平移经参考姿态旋到世界系：XY 投影进放置朝向系，Z 提为高度标量
    t_world = rotate_vector(base_quaternion, correction.translation)
    frame = PlaceHeadingFrame.from_quaternion(base_quaternion)
    forward_m, left_m = frame.world_to_heading((t_world[0], t_world[1]))
    return PlacementMigrationPlan(
        verticality_swing=RigidCorrection(quaternion=swing),
        world_yaw_deg=world_yaw_deg,
        tool_push=ToolPushCorrection(forward_m=forward_m, left_m=left_m),
        height_offset_m=t_world[2],
    )


def _write_journal(path: Path, journal: dict[str, Any]) -> None:
    """journal 原子落盘（写后校验）：终态目标 + 步骤位图，任一时刻磁盘可判定。"""
    write_json_verified(path, journal, error_message="迁移 journal 写后校验失败")


def _load_journal(path: Path) -> dict[str, Any] | None:
    """读取未完成的迁移 journal：不存在返回 None；存在但结构不符抛错（不兜底）。"""
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != _JOURNAL_SCHEMA_VERSION:
        raise ValueError("不支持的迁移 journal 格式")
    steps = data.get("steps")
    if (
        not isinstance(steps, dict)
        or set(steps) != {"verticality", "experience", "height"}
        or not all(isinstance(done, bool) for done in steps.values())
    ):
        raise ValueError("迁移 journal 步骤位图不完整")
    # new_fingerprints 是已迁移代际边界（issue #1046）的锚点：旧格式 journal（#1250，
    # 无该字段）升级后重启应在加载阶段抛可判定错误，而非 _execute 阶段裸 KeyError
    if not isinstance(data.get("new_fingerprints"), dict):
        raise ValueError("迁移 journal 缺少 new_fingerprints（已迁移代际指纹）")
    return data


class PlacementMigrationService:
    """启动期 ΔT_mean 折算迁移编排（issue #1047：journal 意图先行、三步可补完）。

    run() 的两个分支：
    - 磁盘上存在未完成 journal（上次迁移中途崩溃）→ 跳过检测，按 journal 记录的
      终态补完剩余步骤——此时旧样本已随指纹翻转失效、ΔT_mean 恒等短路无法重算，
      journal 是唯一可判定状态；
    - 无 journal → 先对「已迁移代际」（issue #1046）：当前指纹与代际一致说明世界
      仍是迁移后世界，新采调试样本不再折算；否则检测存量 ΔT_mean，需要迁移时先
      落盘 journal（终态目标全部算好），再依次执行三步。
    """

    def __init__(
        self,
        *,
        placement_store,
        verticality_store,
        compensation_store,
        camera_model_store,
        tool_calibration_store=None,
    ) -> None:
        self._placement_store = placement_store
        self._verticality_store = verticality_store
        self._compensation_store = compensation_store
        self._camera_model_store = camera_model_store
        self._tool_calibration_store = tool_calibration_store

    def run(self) -> dict[str, Any] | None:
        """执行或补完迁移；返回审计 dict（补完路径含 completed_from_journal=True）。

        journal 存在 → 按终态补完剩余步骤（崩溃恢复，不经 _plan）；否则走检测：
        当前指纹与已迁移代际一致（issue #1046）直接跳过，需要迁移则先落 journal
        再依次执行三步。
        """
        journal_path = self._placement_store.migration_journal_path
        existing = _load_journal(journal_path)
        if existing is not None:
            return self._execute(existing, recovered=True)
        journal = self._plan()
        if journal is None:
            return None
        _write_journal(journal_path, journal)
        return self._execute(journal, recovered=False)

    # ─── 检测与终态构造（journal 意图的唯一来源） ───

    def _plan(self) -> dict[str, Any] | None:
        """检测存量 ΔT_mean 并一次性构造三个 owner 的终态目标；无需迁移返回 None。"""
        from embodied_agent.calibration.compensation.store import ExperienceState

        cup_fingerprint = (
            self._tool_calibration_store.fingerprint() if self._tool_calibration_store is not None else None
        )
        try:
            old_fingerprints = resolve_calibration_fingerprints(
                self._camera_model_store,
                verticality_fingerprint=self._verticality_store.fingerprint(),
                cup_eccentricity_fingerprint=cup_fingerprint,
            )
        except (LookupError, ValueError):
            return None  # 基础标定未就绪 = 不可能有生效样本，无需迁移
        # 代际边界（issue #1046）：当前指纹与已迁移代际一致 = 世界仍是迁移后世界，
        # 此时活跃 ΔT_mean 只能是迁移后新采的调试样本，不得再折算进生产通道
        if self._placement_store.load_migration_generation() == old_fingerprints:
            return None
        correction = self._placement_store.current_correction(old_fingerprints)
        if correction.distance_m < _IDENTITY_TRANSLATION_M and correction.angle_deg < _IDENTITY_ANGLE_DEG:
            return None

        # 参考姿态：全局相机模型的标定基准拍照姿态（rz 归 0 规范形）右乘旧 ΔR
        stored_model = self._camera_model_store.load()
        if stored_model is None:
            return None
        capture = stored_model.model.reference_pose
        from robot_protocol.pose import rpy_to_quaternion

        delta_r = self._verticality_store.load() or RigidCorrection()
        base_quaternion = quaternion_multiply(rpy_to_quaternion(capture.rx, capture.ry, 0.0), delta_r.quaternion)
        plan = plan_placement_migration(correction=correction, base_quaternion=base_quaternion)

        # 终态 1：roll/pitch 右乘并入垂直度存储（指纹随即翻转，旧样本/旧经验自动失效）
        new_delta_r = RigidCorrection(
            quaternion=quaternion_multiply(delta_r.quaternion, plan.verticality_swing.quaternion)
        )
        reference = self._verticality_store.reference() or {}
        new_reference = {**dict(reference.get("reference") or {}), "placement_migration": "swing 并入（ADR 0013）"}
        # journal 存二次归一化字节；预测 = _execute 实际落盘字节（save 前 RigidCorrection
        # 再归一化一次，评审 P2-1）——使步骤 1 后指纹校验与落盘严格一致，
        # 避免 normalize_quaternion 非幂等导致的低概率理论误报
        new_quaternion = [float(value) for value in normalize_quaternion(new_delta_r.quaternion)]
        new_verticality_fingerprint = self._verticality_store.fingerprint_for(
            normalize_quaternion(new_quaternion), new_reference
        )
        new_fingerprints = resolve_calibration_fingerprints(
            self._camera_model_store,
            verticality_fingerprint=new_verticality_fingerprint,
            cup_eccentricity_fingerprint=cup_fingerprint,
        )

        # 终态 2：补偿经验以新指纹重绑，推压向量与共享 yaw 叠加迁移增量
        state = self._compensation_store.load_state()
        migratable = state.is_bound_to(old_fingerprints) or not state.layer_fingerprints
        if migratable:
            # 绑旧指纹或全新空态：存量经验有效/不存在，迁移增量直接叠加
            push = state.tool_push_estimator
            yaw = state.estimator
        else:
            # 绑着更早一代指纹的失效经验：旧学习值本就不生效，只保留可信的几何迁移增量
            push = ToolPushEstimator()
            yaw = SharedYawEstimator()
        migrated = ExperienceState(
            layer_fingerprints=new_fingerprints,
            xy_active=state.xy_active,
            yaw_active=state.yaw_active,
            estimator=SharedYawEstimator(
                alpha=yaw.alpha,
                yaw_deg=wrap_yaw_deviation_deg(yaw.yaw_deg + plan.world_yaw_deg),
                sample_count=yaw.sample_count,
            ),
            board_anchor=state.board_anchor,
            board_yaw_offset_deg=state.board_yaw_offset_deg,
            tool_push_estimator=ToolPushEstimator(
                alpha=push.alpha,
                reject_radius_m=push.reject_radius_m,
                correction=push.correction.plus_scaled(plan.tool_push, 1.0),
                sample_count=push.sample_count,
            ),
        )

        return {
            "schema_version": _JOURNAL_SCHEMA_VERSION,
            "steps": {"verticality": False, "experience": False, "height": False},
            "verticality": {"quaternion": new_quaternion, "reference": new_reference},
            "verticality_fingerprint": new_verticality_fingerprint,
            "new_fingerprints": new_fingerprints,
            "experience": migrated.to_payload(),
            "height_offset_m": plan.height_offset_m,
            "audit": {
                "plan": {
                    "swing_angle_deg": plan.verticality_swing.angle_deg,
                    "world_yaw_deg": plan.world_yaw_deg,
                    "tool_push": plan.tool_push.to_dict(),
                    "height_offset_m": plan.height_offset_m,
                },
                "source_correction": {
                    "translation": list(correction.translation),
                    "quaternion": list(correction.quaternion),
                },
                "experience_migrated_values": migratable,
            },
        }

    # ─── 三步执行/补完（终态覆盖写，天然幂等，不重算叠加） ───

    def _execute(self, journal: dict[str, Any], *, recovered: bool) -> dict[str, Any]:
        from embodied_agent.calibration.compensation.store import ExperienceState

        journal_path = self._placement_store.migration_journal_path
        steps = journal["steps"]
        if not steps["verticality"]:
            target = journal["verticality"]
            self._verticality_store.save(
                RigidCorrection(quaternion=tuple(target["quaternion"])),
                reference=target["reference"],
            )
            actual = self._verticality_store.fingerprint()
            if actual != journal["verticality_fingerprint"]:
                raise ValueError("垂直度落盘指纹与 journal 预测不一致，经验终态的新指纹绑定失效")
            steps["verticality"] = True
            _write_journal(journal_path, journal)
        if not steps["experience"]:
            self._compensation_store.save_state(ExperienceState.from_payload(journal["experience"]))
            steps["experience"] = True
            _write_journal(journal_path, journal)
        if not steps["height"]:
            self._placement_store.save_place_height_offset(journal["height_offset_m"])
            steps["height"] = True
            _write_journal(journal_path, journal)
        # 审计随附迁移后完整指纹 = 已迁移代际（issue #1046 一次性边界的判定锚点）；
        # 补完路径同样生效——journal 在 _plan 时已携带终态指纹，崩溃恢复不丢代际
        audit = {**journal["audit"], "new_fingerprints": journal["new_fingerprints"]}
        if recovered:
            audit = {**audit, "completed_from_journal": True}
        self._placement_store.save_migration_audit(audit)
        journal_path.unlink(missing_ok=True)
        return audit


def run_placement_migration(
    *,
    placement_store,
    verticality_store,
    compensation_store,
    camera_model_store,
    tool_calibration_store=None,
) -> dict[str, Any] | None:
    """启动时一次性折算迁移；返回审计 dict，无需迁移（代际一致或 ΔT_mean 恒等）返回 None。

    编排收敛在 PlacementMigrationService（issue #1047）：终态 journal 先行落盘，
    三步依次执行、每步后置位图，全部完成后写审计并清 journal——任一步崩溃后
    重启按 journal 终态补完，不产生错误施加也不丢失迁移值。一次性边界由
    已迁移代际保证（issue #1046）：迁移后世界内新采的调试样本不再折算。
    """
    return PlacementMigrationService(
        placement_store=placement_store,
        verticality_store=verticality_store,
        compensation_store=compensation_store,
        camera_model_store=camera_model_store,
        tool_calibration_store=tool_calibration_store,
    ).run()
