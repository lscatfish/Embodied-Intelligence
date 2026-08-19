"""放置校正栈纯合成测试（issue #285）。"""

from __future__ import annotations

import math

import pytest

from embodied_agent.calibration.compensation import ToolPushCorrection
from embodied_agent.calibration.placement import RigidCorrection
from embodied_agent.robot.placement_composition import (
    PlacementCorrectionStack,
    compose_place_pose,
    compose_raw_place_pose,
)
from embodied_agent.robot.placement_math import PickTarget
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
        board_yaw_deg=0.5,
    )

    pose = compose_place_pose(_target(), stack)

    assert (pose.x, pose.y, pose.z) == pytest.approx((0.4, 0.2, 0.051))
    delta_deg = math.degrees(
        2.0 * math.acos(abs(sum(a * b for a, b in zip(pose.quaternion, (1.0, 0.0, 0.0, 0.0), strict=True))))
    )
    assert delta_deg == pytest.approx(2.0, abs=1e-9)


def test_world_yaw_keeps_positive_sign_with_downward_flange() -> None:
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

    before = rotate_vector(baseline.quaternion, (1.0, 0.0, 0.0))
    after = rotate_vector(corrected.quaternion, (1.0, 0.0, 0.0))
    before_deg = math.degrees(math.atan2(before[1], before[0]))
    after_deg = math.degrees(math.atan2(after[1], after[0]))
    delta_deg = (after_deg - before_deg + 180.0) % 360.0 - 180.0
    assert delta_deg == pytest.approx(2.0, abs=1e-9)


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


def test_tool_push_xy_follows_safe_minus_one_degree_not_unfolded_board_angle() -> None:
    capture_quaternion = rpy_to_quaternion(math.pi, 0.0, 0.0)
    capture = RobotPose(
        qw=capture_quaternion[0], qx=capture_quaternion[1], qy=capture_quaternion[2], qz=capture_quaternion[3]
    )
    stack = PlacementCorrectionStack(
        board_yaw_deg=-1.0,
        tool_push_correction=ToolPushCorrection(forward_m=0.002),
    )

    pose = compose_place_pose(_target(capture_pose=capture), stack)

    expected_x = 0.4 + 0.002 * math.cos(math.radians(-1.0))
    expected_y = 0.2 + 0.002 * math.sin(math.radians(-1.0))
    assert (pose.x, pose.y) == pytest.approx((expected_x, expected_y), abs=1e-12)


def test_without_compensation_keeps_verticality_height_and_tool_tip() -> None:
    """剥离经验层（学习 yaw/板 yaw/工具推压）时保留垂直度、高度偏移与工具几何。"""
    tilt = RigidCorrection(quaternion=rpy_to_quaternion(math.radians(1.0), 0.0, 0.0))
    stack = PlacementCorrectionStack(
        verticality_correction=tilt,
        place_height_offset_m=0.001,
        learned_yaw_deg=1.5,
        board_yaw_deg=0.5,
        tool_push_correction=ToolPushCorrection(forward_m=0.003),
        tool_tip=(0.008, -0.005, -0.158),
    )

    reduced = stack.without_compensation()
    pose = compose_place_pose(_target(), reduced)

    assert reduced.verticality_correction is tilt
    assert reduced.place_height_offset_m == pytest.approx(0.001)
    assert reduced.tool_tip == (0.008, -0.005, -0.158)
    assert reduced.learned_yaw_deg == 0.0
    assert reduced.board_yaw_deg == 0.0
    assert reduced.tool_push_correction == ToolPushCorrection()
    assert pose.z == pytest.approx(0.051)
    assert quaternion_angle_deg(pose.quaternion, tilt.quaternion) == pytest.approx(0.0, abs=1e-9)


def test_without_compensation_preserves_tool_tip() -> None:
    """t̄ 是工具几何不是经验补偿（issue #291）：剥离补偿层时随栈保留。"""
    stack = PlacementCorrectionStack(
        learned_yaw_deg=1.5,
        tool_tip=(0.008, -0.005, -0.158),
    )

    reduced = stack.without_compensation()

    assert reduced.tool_tip == (0.008, -0.005, -0.158)
    assert reduced.learned_yaw_deg == 0.0
