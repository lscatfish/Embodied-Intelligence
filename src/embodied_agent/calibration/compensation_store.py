"""放置自动补偿存储层：共享 yaw、工具推压、板位姿与会话恢复状态。

目录结构（runtime_config/calibration/placement_compensation/）：
- experience.json      共享 yaw + 工具推压 + 板位姿 + 启停标记 + 标定指纹（原子写，写后校验）
- sessions/<时间戳>/   会话落盘：samples.json（全特征样本）+ 复检照片
- session.json         崩溃恢复标记（重启后提示人工恢复，不自动续跑）
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

from embodied_agent.atomic_io import (
    clear_session_marker,
    read_session_marker,
    write_json,
    write_json_verified,
    write_session_marker,
)
from embodied_agent.calibration.board_pose import BoardTransform, SlotObservation
from embodied_agent.calibration.compensation import CompensationDeviation
from embodied_agent.calibration.compensation_estimator import (
    CompensationEstimator,
    estimator_class,
    estimator_from_payload,
)
from embodied_agent.calibration.placement import DEFAULT_CALIBRATION_ROOT
from embodied_agent.robot.placement_math import mean_frame_angle_deg, wrap_yaw_deviation_deg

COMPENSATION_SCHEMA_VERSION = 8
# 旧版本经验加载即备份清零，不进反馈回路：
# - v1：yaw 语义已实锤污染（issue #268，参考系为抓取角的假值）；
# - v2：yaw 施加方向实锤反转（issue #272，法兰局部最右乘在 z 反平行下符号翻转，
#   学习闭环正反馈发散），v2 经验值全部不可信。
# v3/v4 的 XY 是按托盘聚合的世界系总量，缺少历史实际工具朝向，不能无损迁移为
# issue #328 的工具朝向系向量。v3 全量清空；v4 只保留独立的板锚点与累计真实转角。
# v5 双层 yaw 按 ADR 0013 决策 ②A 迁移为单层共享 yaw（见 _migrate_v5）。
# v6 → v7（issue #547 闸③）：工具推压估计器新增自适应幅值门字段（噪声尺度/待定链），
# 缺省补全即无损平移（见 _migrate_v6）。
# v7 → v8（issue #566，ADR 0021）：估计器槽位从扁平 dict 包为 {algorithm, state}，
# 补算法名（yaw=ema_plain、工具推压=ema_gated）无损平移（见 _migrate_v7）。
_LEGACY_SCHEMA_VERSIONS_CLEAR = (1, 2, 3)
_SCHEMA_VERSIONS_READABLE = (COMPENSATION_SCHEMA_VERSION,)


@dataclass(frozen=True)
class ExperienceState:
    """补偿经验快照；字段与通道启停、指纹绑定语义集中在一个值对象中。

    板位姿跟随（issue #273，ADR 0011）：board_anchor 记录经验对应的六槽
    constellation（学习/跟随时落盘）；board_yaw_offset_deg 累计板相对锚点的
    真实旋转（不折叠），provider 读取时按 wrap90 折叠施加到放置 yaw。
    v6（issue #331，ADR 0013）：yaw 并单层共享估计器，全局/托盘层启停标记随之取消。
    """

    layer_fingerprints: Mapping[str, str]
    xy_active: bool
    yaw_active: bool
    estimator: CompensationEstimator
    board_anchor: Mapping[str, SlotObservation] | None = None
    board_yaw_offset_deg: float = 0.0
    tool_push_estimator: CompensationEstimator = field(default_factory=lambda: estimator_class("ema_gated")())

    def __post_init__(self) -> None:
        object.__setattr__(self, "layer_fingerprints", MappingProxyType(dict(self.layer_fingerprints)))
        for field_name in ("xy_active", "yaw_active"):
            object.__setattr__(self, field_name, bool(getattr(self, field_name)))
        if self.board_anchor is not None:
            object.__setattr__(self, "board_anchor", MappingProxyType(dict(self.board_anchor)))
        object.__setattr__(self, "board_yaw_offset_deg", float(self.board_yaw_offset_deg))

    @classmethod
    def empty(cls) -> ExperienceState:
        return cls({}, True, True, estimator_class("ema_plain")())

    @classmethod
    def from_payload(cls, data: Mapping[str, Any]) -> ExperienceState:
        anchor_data = data.get("board_anchor")
        anchor = (
            None
            if anchor_data is None
            else {
                key: SlotObservation(
                    x_m=float(entry["x_m"]), y_m=float(entry["y_m"]), frame_angle_deg=float(entry["frame_angle_deg"])
                )
                for key, entry in anchor_data.items()
            }
        )
        return cls(
            layer_fingerprints=dict(data.get("layer_fingerprints", {})),
            xy_active=bool(data.get("xy_active", True)),
            yaw_active=bool(data.get("yaw_active", True)),
            estimator=estimator_from_payload(
                *_estimator_slot(data.get("estimator", {}), default_algorithm="ema_plain")
            ),
            board_anchor=anchor,
            board_yaw_offset_deg=float(data.get("board_yaw_offset_deg", 0.0)),
            tool_push_estimator=estimator_from_payload(
                *_estimator_slot(data.get("tool_push_estimator", {}), default_algorithm="ema_gated")
            ),
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "schema_version": COMPENSATION_SCHEMA_VERSION,
            "layer_fingerprints": dict(self.layer_fingerprints),
            "xy_active": self.xy_active,
            "yaw_active": self.yaw_active,
            "estimator": {"algorithm": self.estimator.algorithm_name, "state": self.estimator.to_dict()},
            "board_anchor": (
                None
                if self.board_anchor is None
                else {
                    key: {"x_m": slot.x_m, "y_m": slot.y_m, "frame_angle_deg": slot.frame_angle_deg}
                    for key, slot in self.board_anchor.items()
                }
            ),
            "board_yaw_offset_deg": self.board_yaw_offset_deg,
            "tool_push_estimator": {
                "algorithm": self.tool_push_estimator.algorithm_name,
                "state": self.tool_push_estimator.to_dict(),
            },
        }

    def activation_flags(self) -> dict[str, bool]:
        return {
            "xy_active": self.xy_active,
            "yaw_active": self.yaw_active,
        }

    def is_bound_to(self, fingerprints: Mapping[str, str]) -> bool:
        return bool(self.layer_fingerprints) and self.layer_fingerprints == fingerprints

    def board_yaw_deviation(self) -> CompensationDeviation:
        """板 yaw 偏移（wrap90 折叠）的偏差形态——生产 provider 与 place_verify 工具
        共用同一施加口径（ADR 0011）；通道安全阀掩码由调用方施加。"""
        return CompensationDeviation(yaw_deg=wrap_yaw_deviation_deg(self.board_yaw_offset_deg))

    def with_activation(
        self,
        *,
        xy_active: bool | None = None,
        yaw_active: bool | None = None,
    ) -> ExperienceState:
        """变更启停标记，保留经验采集时绑定的指纹与估计值。"""
        return replace(
            self,
            xy_active=self.xy_active if xy_active is None else xy_active,
            yaw_active=self.yaw_active if yaw_active is None else yaw_active,
        )

    def reset_for_current_calibration(self, fingerprints: Mapping[str, str]) -> ExperienceState:
        """清空估计值并绑定调用时解析到的当前标定指纹；锚点与板 yaw 偏移随经验一并作废。"""
        return replace(
            self,
            layer_fingerprints=fingerprints,
            estimator=estimator_class("ema_plain")(),
            board_anchor=None,
            board_yaw_offset_deg=0.0,
            tool_push_estimator=estimator_class("ema_gated")(),
        )

    def for_session_checkpoint(self, session_fingerprints: Mapping[str, str]) -> ExperienceState:
        """保存学习检查点时绑定会话启动阶段锁定的标定指纹。"""
        return replace(self, layer_fingerprints=session_fingerprints)

    def with_board_anchor(self, anchor: Mapping[str, SlotObservation]) -> ExperienceState:
        """记录板位姿锚点（学习会话建档 / 旧经验首局自举）。不动估计值。"""
        return replace(self, board_anchor=dict(anchor))

    def with_board_follow(
        self, transform: BoardTransform, observed_anchor: Mapping[str, SlotObservation]
    ) -> ExperienceState:
        """板位姿跟随：只累计安全 yaw 的真实来源角并更新锚点，不改工具经验。

        锚点更新（ADR 0013 仅中心观测配套）：观测到的槽用新鲜观测；被已放块遮挡
        缺测的槽由 M 从旧锚点传播——刚性板上传播与直接测量同效，锚点始终保持完整。
        传播/折叠数学归 BoardTransform 施加器单点（issue #388）；观测优先合并、
        缺测传播决策与 board_yaw_offset_deg 累计（真实转角不折叠）留在本方法。
        """
        new_anchor: dict[str, SlotObservation] = {}
        for key, slot in (self.board_anchor or {}).items():
            if key in observed_anchor:
                new_anchor[key] = observed_anchor[key]
                continue
            new_anchor[key] = transform.apply_slot(slot)
        for key, slot in observed_anchor.items():
            new_anchor.setdefault(key, slot)
        return replace(
            self,
            board_anchor=new_anchor,
            board_yaw_offset_deg=self.board_yaw_offset_deg + transform.rotation_deg,
        )


def _anchor_from_payload(data: Mapping[str, Any]) -> dict[str, SlotObservation] | None:
    anchor_data = data.get("board_anchor")
    if anchor_data is None:
        return None
    return {
        key: SlotObservation(
            x_m=float(entry["x_m"]), y_m=float(entry["y_m"]), frame_angle_deg=float(entry["frame_angle_deg"])
        )
        for key, entry in anchor_data.items()
    }


def _estimator_slot(slot: Mapping[str, Any], *, default_algorithm: str) -> tuple[str, dict[str, Any]]:
    """拆 v8 估计器槽位 {algorithm, state}；槽位缺失时按缺省算法给空 state（重建空估计器）。"""
    if not slot:
        return default_algorithm, {}
    return str(slot["algorithm"]), dict(slot.get("state", {}))


def _migrate_v4(data: Mapping[str, Any]) -> ExperienceState:
    """v4 → v6：旧聚合 XY/yaw 反馈不可无损迁移（缺少历史实际工具朝向），清空；
    与工具经验独立的板锚点、累计真实转角、指纹和通道开关保留。"""
    return ExperienceState(
        layer_fingerprints=dict(data.get("layer_fingerprints", {})),
        xy_active=bool(data.get("xy_active", True)),
        yaw_active=bool(data.get("yaw_active", True)),
        estimator=estimator_class("ema_plain")(),
        board_anchor=_anchor_from_payload(data),
        board_yaw_offset_deg=float(data.get("board_yaw_offset_deg", 0.0)),
        tool_push_estimator=estimator_class("ema_gated")(),
    )


def _migrate_v5(data: Mapping[str, Any]) -> ExperienceState:
    """v5 → v6（ADR 0013 决策 ②A）：各托盘合成 yaw 经 4θ 圆均值合并为单层共享 yaw
    初始值（槽间差异已裁决为噪声，平均即去噪）；合并样本数记为托盘数，保证下一条
    样本走 alpha 积分而非全量覆盖。工具推压向量、板锚点、累计转角、指纹、通道开关保留。"""
    trays = data.get("estimator", {}).get("trays", {})
    yaws = [wrap_yaw_deviation_deg(float(entry["yaw_deg"])) for entry in trays.values()]
    merged = mean_frame_angle_deg(yaws) if yaws else None
    estimator = estimator_class("ema_plain")(
        yaw_deg=merged if merged is not None else 0.0,
        sample_count=len(yaws) if merged is not None else 0,
    )
    return ExperienceState(
        layer_fingerprints=dict(data.get("layer_fingerprints", {})),
        xy_active=bool(data.get("xy_active", True)),
        yaw_active=bool(data.get("yaw_active", True)),
        estimator=estimator,
        board_anchor=_anchor_from_payload(data),
        board_yaw_offset_deg=float(data.get("board_yaw_offset_deg", 0.0)),
        tool_push_estimator=estimator_from_payload("ema_gated", dict(data.get("tool_push_estimator", {}))),
    )


def _migrate_v6(data: Mapping[str, Any]) -> ExperienceState:
    """v6 → v7 → v8（issue #547 闸③ + issue #566）：幅值门新字段由 from_dict 缺省补全
    （v7 形状），再补算法名包为 v8 形状；既有估计值与其他状态无损平移。"""
    return _migrate_v7(data)


def _migrate_v7(data: Mapping[str, Any]) -> ExperienceState:
    """v7 → v8（issue #566，ADR 0021）：估计器两槽位从扁平 dict 包为 {algorithm, state}，
    补算法名（yaw=ema_plain、工具推压=ema_gated）无损平移。"""
    return ExperienceState.from_payload(
        {
            **data,
            "estimator": {"algorithm": "ema_plain", "state": dict(data.get("estimator", {}))},
            "tool_push_estimator": {"algorithm": "ema_gated", "state": dict(data.get("tool_push_estimator", {}))},
        }
    )


class PlacementCompensationStore:
    """补偿经验与会话数据的持久化仓库；全局经验始终可整体重写（递推量快照）。"""

    def __init__(self, calibration_root: Path | str = DEFAULT_CALIBRATION_ROOT) -> None:
        self.root = Path(calibration_root) / "placement_compensation"
        self.experience_path = self.root / "experience.json"
        self.sessions_dir = self.root / "sessions"
        self.session_marker_path = self.root / "session.json"

    # ─── 经验快照 ───

    def load_state(self) -> ExperienceState:
        """读取经验快照；文件缺失返回空态，格式/版本错误显式报错。

        v1-v3 旧经验备份清零。v4 备份后清空旧 yaw/世界系 XY 反馈经验，但把
        与工具经验独立的板锚点、累计真实转角、指纹和安全开关迁移为新版本。
        v5 备份后把双层 yaw 按 4θ 圆均值合并为单层共享 yaw（ADR 0013）。
        v6 备份后缺省补全幅值门字段平移为 v7（issue #547）。
        v7 备份后把估计器两槽位包为 {algorithm, state} 平移为 v8（issue #566，ADR 0021）。
        """
        if not self.experience_path.exists():
            return ExperienceState.empty()
        data = json.loads(self.experience_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("schema_version") in _LEGACY_SCHEMA_VERSIONS_CLEAR:
            schema_version = int(data["schema_version"])
            backup = self.experience_path.with_name(
                f"experience.v{schema_version}.{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.bak"
            )
            self.experience_path.replace(backup)
            return ExperienceState.empty()
        if isinstance(data, dict) and data.get("schema_version") in (4, 5, 6, 7):
            schema_version = int(data["schema_version"])
            backup = self.experience_path.with_name(
                f"experience.v{schema_version}.{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.bak"
            )
            migrated = (
                _migrate_v4(data)
                if schema_version == 4
                else _migrate_v5(data)
                if schema_version == 5
                else _migrate_v6(data)
                if schema_version == 6
                else _migrate_v7(data)
            )
            shutil.copyfile(self.experience_path, backup)
            self.save_state(migrated)
            return migrated
        if not isinstance(data, dict) or data.get("schema_version") not in _SCHEMA_VERSIONS_READABLE:
            raise ValueError("不支持的放置补偿经验格式")
        return ExperienceState.from_payload(data)

    def save_state(self, state: ExperienceState) -> None:
        write_json_verified(
            self.experience_path,
            state.to_payload(),
            error_message="放置补偿经验写后校验失败",
        )

    # ─── 会话数据 ───

    def new_session_dir(self) -> Path:
        session_dir = self.sessions_dir / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}"
        session_dir.mkdir(parents=True, exist_ok=False)
        return session_dir

    def save_session_payload(self, session_dir: Path, payload: dict[str, Any]) -> None:
        write_json(session_dir / "samples.json", payload)

    def copy_image(self, session_dir: Path, source_path: str, filename: str) -> str:
        shutil.copyfile(source_path, session_dir / filename)
        return filename

    # ─── 崩溃恢复标记 ───

    def save_session_marker(self, session: dict[str, Any]) -> None:
        write_session_marker(self.session_marker_path, session, schema_version=COMPENSATION_SCHEMA_VERSION)

    def load_session_marker(self) -> dict[str, Any] | None:
        # 旧 schema 会话不能续写到新经验语义，直接作废删文件（不触发自动续跑）——
        # 与放置校正/垂直度的抛错语义有意不一致，discard_stale 参数化保留（issue #399）
        return read_session_marker(
            self.session_marker_path,
            schema_version=COMPENSATION_SCHEMA_VERSION,
            error_message="不支持的放置补偿会话标记格式",
            discard_stale=True,
        )

    def clear_session_marker(self) -> None:
        clear_session_marker(self.session_marker_path)


__all__ = ["COMPENSATION_SCHEMA_VERSION", "ExperienceState", "PlacementCompensationStore"]
