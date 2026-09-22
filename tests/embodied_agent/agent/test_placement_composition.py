# SPDX-License-Identifier: Apache-2.0
"""放置校正栈纯合成测试（issue #285）。"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from embodied_agent.robot.placement.composition import (
    PlacementCorrectionStack,
    compose_oriented_place_pose,
    compose_place_pose,
    compose_raw_place_pose,
)
from embodied_agent.robot.placement.math import CarriedOrientation, PickTarget
from robot_protocol.compensation_math import RigidCorrection, ToolPushCorrection, apply_world_compensation
from robot_protocol.pose import RobotPose, quaternion_angle_deg, rotate_vector, rpy_to_quaternion


def _target(*, capture_pose: RobotPose | None = None) -> PickTarget:
    return PickTarget(
        x=0.4,
        y=0.2,
        z=0.05,
        angle_deg=0.0,
        capture_pose=capture_pose or RobotPose(),
    )


def test_identity_stack_matches_raw_target() -> None:
    target = _target()
    raw = compose_raw_place_pose(target, RigidCorrection())
    composed = compose_place_pose(target, PlacementCorrectionStack())

    assert composed == raw
    assert (composed.x, composed.y, composed.z) == pytest.approx((0.4, 0.2, 0.05))


def test_stack_applies_yaw_then_push_then_height() -> None:
    stack = PlacementCorrectionStack(
        place_height_offset_m=0.001,
        learned_yaw_deg=1.5,
    )

    pose = compose_place_pose(_target(), stack)

    assert (pose.x, pose.y, pose.z) == pytest.approx((0.4, 0.2, 0.051))
    delta_deg = math.degrees(
        2.0 * math.acos(abs(sum(a * b for a, b in zip(pose.quaternion, (1.0, 0.0, 0.0, 0.0), strict=True))))
    )
    assert delta_deg == pytest.approx(1.5, abs=1e-9)


def test_world_yaw_keeps_positive_sign_with_downward_flange() -> None:
    """组合层接线断言：learned_yaw 经 apply_world_compensation 世界系左乘一次施加。

    世界系 yaw 符号数学（+γ 绕世界 z 逆时针、法兰 z 朝下不反转）已锁在 L0
    test_compensation.TestApplyWorldCompensation，本层以生产数学为 oracle 只锁
    「组合层走世界系 yaw 通道，不下沉为法兰局部右乘」（issue #684 去重）。
    """
    capture_quaternion = rpy_to_quaternion(0.0, math.pi, math.radians(-90.0))
    capture = RobotPose(
        x=0.5,
        y=0.0,
        z=0.25,
        qw=capture_quaternion[0],
        qx=capture_quaternion[1],
        qy=capture_quaternion[2],
        qz=capture_quaternion[3],
    )
    baseline = compose_place_pose(_target(capture_pose=capture), PlacementCorrectionStack())
    corrected = compose_place_pose(
        _target(capture_pose=capture),
        PlacementCorrectionStack(learned_yaw_deg=2.0),
    )

    expected = apply_world_compensation(baseline, dx_m=0.0, dy_m=0.0, yaw_deg=2.0)
    assert corrected.quaternion == pytest.approx(expected.quaternion, abs=1e-12)
    # 位置不变（纯 yaw 补偿）
    assert (corrected.x, corrected.y, corrected.z) == pytest.approx((baseline.x, baseline.y, baseline.z), abs=1e-12)


def test_tool_push_xy_uses_heading_after_world_yaw() -> None:
    capture_quaternion = rpy_to_quaternion(math.pi, 0.0, 0.0)
    capture = RobotPose(
        qw=capture_quaternion[0], qx=capture_quaternion[1], qy=capture_quaternion[2], qz=capture_quaternion[3]
    )
    stack = PlacementCorrectionStack(
        learned_yaw_deg=90.0,
        tool_push_correction=ToolPushCorrection(forward_m=0.002),
    )

    pose = compose_place_pose(_target(capture_pose=capture), stack)

    assert (pose.x, pose.y, pose.z) == pytest.approx((0.4, 0.202, 0.05), abs=1e-12)


def test_tool_push_xy_follows_slot_angle_heading() -> None:
    """推压方向跟随放置朝向：#1892 后放置 rz = 槽实测角（原板 yaw 通道已退役）——
    目标角 −1°（mod 90 折叠语义内的安全值）时推压沿 −1° 朝向。"""
    capture_quaternion = rpy_to_quaternion(math.pi, 0.0, 0.0)
    capture = RobotPose(
        qw=capture_quaternion[0], qx=capture_quaternion[1], qy=capture_quaternion[2], qz=capture_quaternion[3]
    )
    stack = PlacementCorrectionStack(
        tool_push_correction=ToolPushCorrection(forward_m=0.002),
    )

    target = PickTarget(x=0.4, y=0.2, z=0.05, angle_deg=-1.0, capture_pose=capture)
    pose = compose_place_pose(target, stack)

    expected_x = 0.4 + 0.002 * math.cos(math.radians(-1.0))
    expected_y = 0.2 + 0.002 * math.sin(math.radians(-1.0))
    assert (pose.x, pose.y) == pytest.approx((expected_x, expected_y), abs=1e-12)


def test_without_compensation_keeps_verticality_and_height() -> None:
    """剥离经验层（学习 yaw/板 yaw/工具推压）时保留垂直度与高度偏移。"""
    tilt = RigidCorrection(quaternion=rpy_to_quaternion(math.radians(1.0), 0.0, 0.0))
    stack = PlacementCorrectionStack(
        verticality_correction=tilt,
        place_height_offset_m=0.001,
        learned_yaw_deg=1.5,
        tool_push_correction=ToolPushCorrection(forward_m=0.003),
    )

    reduced = stack.without_compensation()
    pose = compose_place_pose(_target(), reduced)

    assert reduced.verticality_correction is tilt
    assert reduced.place_height_offset_m == pytest.approx(0.001)
    assert reduced.learned_yaw_deg == 0.0
    assert reduced.tool_push_correction == ToolPushCorrection()
    assert pose.z == pytest.approx(0.051)
    assert quaternion_angle_deg(pose.quaternion, tilt.quaternion) == pytest.approx(0.0, abs=1e-9)


# ─── 放置 rz = 槽实测角就近对正（issue #1892）───


def _capture_pose(rz_deg: float) -> RobotPose:
    """放置目标拍照位姿替身（法兰朝下 rx=π，rz 指定）。"""
    quaternion = rpy_to_quaternion(math.pi, 0.0, math.radians(rz_deg))
    return RobotPose(qw=quaternion[0], qx=quaternion[1], qy=quaternion[2], qz=quaternion[3])


def test_place_rz_follows_slot_measured_angle() -> None:
    """槽实测 +3°、拍照位姿 rz=−90°（观察位航点）→ 放置 rz=−87°（托盘摆角进入执行链）。

    issue #1892 回归锁：旧实现锁拍照位姿 rz，槽角被丢弃，托盘摆 +3° 时块全部
    扭 +3° 入槽（22:26 轮六块实测 +3.0~+4.1°）。
    """
    target = PickTarget(x=0.4, y=0.2, z=0.05, angle_deg=3.0, capture_pose=_capture_pose(-90.0))

    pose = compose_place_pose(target, PlacementCorrectionStack())

    assert math.degrees(pose.rz) == pytest.approx(-87.0, abs=1e-9)


def test_place_rz_nearest_alignment_bounds_travel_to_45() -> None:
    """就近对正：槽角 40° 相对航点 −90° 选 −50° 分支（行进 40° ≤45°），不转到 +40°。"""
    target = PickTarget(x=0.4, y=0.2, z=0.05, angle_deg=40.0, capture_pose=_capture_pose(-90.0))

    pose = compose_place_pose(target, PlacementCorrectionStack())

    assert math.degrees(pose.rz) == pytest.approx(-50.0, abs=1e-9)


def test_place_rz_zero_angle_keeps_waypoint_lock_behavior() -> None:
    """目标角缺信息（0° 且航点 yaw ≡ 0° mod 90）→ 与旧锁 rz 行为逐位一致。"""
    target = PickTarget(x=0.4, y=0.2, z=0.05, angle_deg=0.0, capture_pose=_capture_pose(-90.0))

    pose = compose_place_pose(target, PlacementCorrectionStack())

    assert math.degrees(pose.rz) == pytest.approx(-90.0, abs=1e-9)


def test_place_rz_slot_angle_composes_with_learned_yaw() -> None:
    """槽角通道与学习 yaw 正交叠加：槽 +3° + 学习残余 +2° → rz = −87°+2° = −85°。"""
    target = PickTarget(x=0.4, y=0.2, z=0.05, angle_deg=3.0, capture_pose=_capture_pose(-90.0))
    stack = PlacementCorrectionStack(learned_yaw_deg=2.0)

    pose = compose_place_pose(target, stack)

    assert math.degrees(pose.rz) == pytest.approx(-85.0, abs=1e-9)


# ─── 叠放定向放置纯合成（工包 E，issue #1814）───


def _rz_pose(rz_deg: float) -> RobotPose:
    """rz 指定的位姿（四元数构造，rz 经派生属性读回）。"""
    quaternion = rpy_to_quaternion(0.0, 0.0, math.radians(rz_deg))
    return RobotPose(qw=quaternion[0], qx=quaternion[1], qy=quaternion[2], qz=quaternion[3])


def _grasp_pose(rz_deg: float) -> RobotPose:
    """拾取后实测法兰位姿替身：工具 x 轴世界朝向 = rz（模 90 即源块角）。

    rx=π（绕工具 x 翻转，法兰 z 朝下）与生产吸附姿态同构且保持「工具 x 朝向 =
    rz 输入」；ry=π 会使工具 x 轴差 180°，不作替身。
    """
    quaternion = rpy_to_quaternion(math.pi, 0.0, math.radians(rz_deg))
    return RobotPose(x=0.0, y=0.0, z=0.3, qw=quaternion[0], qx=quaternion[1], qy=quaternion[2], qz=quaternion[3])


def _tool_heading_deg(pose: RobotPose) -> float:
    """法兰工具 x 轴在世界 XY 平面的朝向（度）——持块边方向的观测口径。"""
    axis = rotate_vector(pose.quaternion, (1.0, 0.0, 0.0))
    return math.degrees(math.atan2(axis[1], axis[0]))


def test_oriented_pose_equivalent_under_90_degree_grasp() -> None:
    """90° 等价例（issue #1814 示例）：源 10° 抓取等价 100°，承载 30° → 法兰 120°。

    物块随法兰刚体跟随：法兰转 20°（=wrap90(30−10)），工具 x 轴朝向 120°、
    物块角 120 mod 90 = 30°，与承载块对齐；位置平移到目标 xy/z。
    """
    carried = CarriedOrientation(source_angle_deg=10.0, grasp_pose=_grasp_pose(100.0))
    target = PickTarget(x=0.4, y=0.2, z=0.12, angle_deg=30.0, capture_pose=_rz_pose(100.0))

    pose = compose_oriented_place_pose(target, carried, PlacementCorrectionStack())

    assert _tool_heading_deg(pose) == pytest.approx(120.0, abs=1e-6)
    assert (pose.x, pose.y, pose.z) == pytest.approx((0.4, 0.2, 0.12), abs=1e-12)


def test_oriented_pose_folds_negative_corner_difference() -> None:
    """角差折叠例：源 44° 承载 −44° → 转动 2°（wrap90(−88) = +2，就近消角）。"""
    carried = CarriedOrientation(source_angle_deg=44.0, grasp_pose=_grasp_pose(44.0))
    target = PickTarget(x=0.4, y=0.2, z=0.12, angle_deg=-44.0, capture_pose=_rz_pose(44.0))

    pose = compose_oriented_place_pose(target, carried, PlacementCorrectionStack())

    assert _tool_heading_deg(pose) == pytest.approx(46.0, abs=1e-6)


def test_oriented_pose_verticality_applied_only_via_grasp_pose() -> None:
    """垂直度只施加一次：实测 grasp_pose 姿态整块沿用，栈中 ΔR 不再消费。

    姿态 oracle = Rz(ΔRz) ⊗ grasp_q（世界系左乘）；stack.verticality_correction
    设非单位旋量，输出与未设时逐位相同（纯函数不读该层）。
    """
    carried = CarriedOrientation(source_angle_deg=10.0, grasp_pose=_grasp_pose(100.0))
    target = PickTarget(x=0.4, y=0.2, z=0.12, angle_deg=30.0, capture_pose=_rz_pose(100.0))
    tilt = RigidCorrection(quaternion=rpy_to_quaternion(math.radians(1.0), 0.0, 0.0))
    stacked = compose_oriented_place_pose(target, carried, PlacementCorrectionStack(verticality_correction=tilt))

    plain = compose_oriented_place_pose(target, carried, PlacementCorrectionStack())
    expected = apply_world_compensation(
        replace(carried.grasp_pose, x=0.4, y=0.2, z=0.12), dx_m=0.0, dy_m=0.0, yaw_deg=20.0
    )
    assert stacked.quaternion == pytest.approx(plain.quaternion, abs=1e-15)
    assert stacked.quaternion == pytest.approx(expected.quaternion, abs=1e-12)


def test_oriented_pose_eccentricity_applied_once() -> None:
    """杯尖偏心只回退一次：[Rz(曝光参考) − Rz(最终法兰)]·w，闭式解作 oracle。"""
    carried = CarriedOrientation(source_angle_deg=0.0, grasp_pose=_grasp_pose(0.0))
    # 承载 30°（Δ=30°）分离旋转与偏心两项：曝光参考 0°、最终法兰 30°
    target = PickTarget(x=0.4, y=0.2, z=0.12, angle_deg=30.0, capture_pose=_rz_pose(0.0))
    stack = PlacementCorrectionStack(grip_eccentricity_xy=(0.01, 0.0))

    pose = compose_oriented_place_pose(target, carried, stack)

    # 手工 oracle：工具朝向 30°；offset = (cos0 − cos30, sin0 − sin30)·(0.01, 0)
    expected_dx = 0.01 * (1.0 - math.cos(math.radians(30.0)))
    expected_dy = 0.01 * (0.0 - math.sin(math.radians(30.0)))
    assert (pose.x, pose.y) == pytest.approx((0.4 + expected_dx, 0.2 + expected_dy), abs=1e-12)


def test_oriented_pose_height_offset_and_no_extra_yaw_layers() -> None:
    """高度偏移施加；板 yaw/学习 yaw/工具推压经验层全部不消费。"""
    carried = CarriedOrientation(source_angle_deg=10.0, grasp_pose=_grasp_pose(100.0))
    target = PickTarget(x=0.4, y=0.2, z=0.12, angle_deg=30.0, capture_pose=_rz_pose(100.0))
    stack = PlacementCorrectionStack(
        place_height_offset_m=0.001,
        learned_yaw_deg=5.0,
        tool_push_correction=ToolPushCorrection(forward_m=0.002),
    )

    pose = compose_oriented_place_pose(target, carried, stack)

    # 位置：高度偏移仅此一处，xy 不被推压/偏心（偏心为零向量）挪动
    assert (pose.x, pose.y, pose.z) == pytest.approx((0.4, 0.2, 0.121), abs=1e-12)
    # 姿态：ΔRz = 20°，学习 yaw（5°）不进入
    assert _tool_heading_deg(pose) == pytest.approx(120.0, abs=1e-6)
