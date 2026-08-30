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

原子性靠指纹链保证而非事务：ΔR 落盘即改变垂直度指纹，旧 ΔT_mean 样本与未迁移的
补偿经验随之自动失效（指纹不匹配 = 不生效，永远不会错用）；补偿经验随后以新指纹
一次性绑定落盘。迁移中途崩溃的任一中间态都是「经验失效待重学」，不产生错误施加。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from embodied_agent.calibration.compensation.core import SharedYawEstimator, ToolPushEstimator
from embodied_agent.calibration.placement.correction import resolve_calibration_fingerprints
from robot_protocol.compensation_math import PlaceHeadingFrame, RigidCorrection, ToolPushCorrection
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import normalize_quaternion, quaternion_inverse, quaternion_multiply, rotate_vector

# 视为「无需迁移」的 ΔT_mean 量级下限（平移 1μm / 旋转 0.001°）
_IDENTITY_TRANSLATION_M = 1e-6
_IDENTITY_ANGLE_DEG = 1e-3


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


def run_placement_migration(
    *,
    placement_store,
    verticality_store,
    compensation_store,
    camera_model_store,
    tool_calibration_store=None,
) -> dict[str, Any] | None:
    """启动时一次性折算迁移；返回审计 dict，无需迁移（ΔT_mean 恒等）返回 None。

    步骤顺序保证崩溃安全：先落新 ΔR（旧样本/旧经验因指纹变化自动失效），再以新指纹
    绑定落盘迁移后的补偿经验，最后写高度偏移与审计文件。任一中断点都不会产生错误施加。
    """
    cup_fingerprint = tool_calibration_store.fingerprint() if tool_calibration_store is not None else None
    try:
        old_fingerprints = resolve_calibration_fingerprints(
            camera_model_store,
            verticality_fingerprint=verticality_store.fingerprint(),
            cup_eccentricity_fingerprint=cup_fingerprint,
        )
    except (LookupError, ValueError):
        return None  # 基础标定未就绪 = 不可能有生效样本，无需迁移
    correction = placement_store.current_correction(old_fingerprints)
    if correction.distance_m < _IDENTITY_TRANSLATION_M and correction.angle_deg < _IDENTITY_ANGLE_DEG:
        return None

    # 参考姿态：全局相机模型的标定基准拍照姿态（rz 归 0 规范形）右乘旧 ΔR
    stored_model = camera_model_store.load()
    if stored_model is None:
        return None
    capture = stored_model.model.reference_pose
    from robot_protocol.pose import rpy_to_quaternion

    delta_r = verticality_store.load() or RigidCorrection()
    base_quaternion = quaternion_multiply(rpy_to_quaternion(capture.rx, capture.ry, 0.0), delta_r.quaternion)
    plan = plan_placement_migration(correction=correction, base_quaternion=base_quaternion)

    # 1. roll/pitch 并入垂直度存储（指纹随即变化，旧样本/旧经验自动失效——安全方向）
    new_delta_r = RigidCorrection(quaternion=quaternion_multiply(delta_r.quaternion, plan.verticality_swing.quaternion))
    reference = verticality_store.reference() or {}
    verticality_store.save(
        new_delta_r,
        reference={**dict(reference.get("reference") or {}), "placement_migration": "swing 并入（ADR 0013）"},
    )

    # 2. 补偿经验以新指纹重绑：推压向量与共享 yaw 叠加迁移增量
    new_fingerprints = resolve_calibration_fingerprints(
        camera_model_store,
        verticality_fingerprint=verticality_store.fingerprint(),
        cup_eccentricity_fingerprint=cup_fingerprint,
    )
    state = compensation_store.load_state()
    migratable = state.is_bound_to(old_fingerprints) or not state.layer_fingerprints
    if migratable:
        # 绑旧指纹或全新空态：存量经验有效/不存在，迁移增量直接叠加
        push = state.tool_push_estimator
        yaw = state.estimator
    else:
        # 绑着更早一代指纹的失效经验：旧学习值本就不生效，只保留可信的几何迁移增量
        push = ToolPushEstimator()
        yaw = SharedYawEstimator()
    migrated = state.__class__(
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
    compensation_store.save_state(migrated)

    # 3. 高度偏移独立标量落盘 + 审计
    placement_store.save_place_height_offset(plan.height_offset_m)
    audit = {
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
    }
    placement_store.save_migration_audit(audit)
    return audit
