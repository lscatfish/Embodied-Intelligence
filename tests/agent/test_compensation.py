"""放置自动补偿校正数学层（issue #265）：偏差口径、样本推导、世界系施加、双层递推估计器。"""

from __future__ import annotations

import math

import pytest

from embodied_agent.calibration.compensation import (
    CompensationDeviation,
    CompensationEstimator,
    PlaceHeadingFrame,
    ToolPushCorrection,
    ToolPushEstimator,
    apply_world_compensation,
    frame_yaw_error_deg,
    transport_rotation_deg,
    wrap_yaw_deviation_deg,
)
from embodied_agent.calibration.placement import _quaternion_multiply, _rotate_vector
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion


def _downward_pose(yaw_deg: float = -89.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(0.0, math.pi, math.radians(yaw_deg))
    return RobotPose(x=0.4, y=-0.2, z=0.12, qw=qw, qx=qx, qy=qy, qz=qz)


class TestWrapYawDeviation:
    def test_folds_to_half_open_interval(self):
        assert wrap_yaw_deviation_deg(89.0) == pytest.approx(-1.0)
        assert wrap_yaw_deviation_deg(-46.0) == pytest.approx(44.0)
        assert wrap_yaw_deviation_deg(45.0) == pytest.approx(-45.0)
        assert wrap_yaw_deviation_deg(-45.0) == pytest.approx(-45.0)
        assert wrap_yaw_deviation_deg(0.0) == pytest.approx(0.0)


class TestPlaceHeadingFrame:
    @pytest.mark.parametrize("yaw_deg", [0.0, 44.0, -44.0, -1.0, 179.0])
    def test_heading_comes_from_projected_tool_x(self, yaw_deg):
        quaternion = rpy_to_quaternion(math.radians(179.0), math.radians(2.0), math.radians(yaw_deg))

        frame = PlaceHeadingFrame.from_quaternion(quaternion)

        assert math.degrees(frame.heading_rad) == pytest.approx(yaw_deg, abs=1e-9)

    def test_world_and_heading_vectors_round_trip(self):
        frame = PlaceHeadingFrame(math.radians(37.0))
        world = (0.0023, -0.0017)

        heading = frame.world_to_heading(world)
        restored = frame.heading_to_world(heading)

        assert restored == pytest.approx(world, abs=1e-12)

    def test_known_quarter_turn_direction(self):
        frame = PlaceHeadingFrame(math.radians(90.0))

        assert frame.heading_to_world((0.002, 0.0)) == pytest.approx((0.0, 0.002), abs=1e-12)
        assert frame.world_to_heading((0.0, 0.002)) == pytest.approx((0.002, 0.0), abs=1e-12)

    def test_vertical_tool_x_has_no_horizontal_heading(self):
        quaternion = rpy_to_quaternion(0.0, math.pi / 2.0, 0.0)

        with pytest.raises(ValueError, match="工具 X 轴没有稳定的水平投影"):
            PlaceHeadingFrame.from_quaternion(quaternion)

    def test_wrap90_branch_rotates_push_direction_by_actual_minus_88_degrees(self):
        before = PlaceHeadingFrame(math.radians(wrap_yaw_deviation_deg(44.0))).heading_to_world((1.0, 0.0))
        after = PlaceHeadingFrame(math.radians(wrap_yaw_deviation_deg(46.0))).heading_to_world((1.0, 0.0))
        before_angle = math.degrees(math.atan2(before[1], before[0]))
        after_angle = math.degrees(math.atan2(after[1], after[0]))
        actual_change = (after_angle - before_angle + 180.0) % 360.0 - 180.0

        assert actual_change == pytest.approx(-88.0, abs=1e-9)

    @pytest.mark.parametrize(
        ("board_rotation_deg", "safe_yaw_deg"),
        [(0.0, 0.0), (44.0, 44.0), (46.0, -44.0), (89.0, -1.0)],
    )
    def test_board_rotation_uses_safe_actual_yaw(self, board_rotation_deg, safe_yaw_deg):
        assert wrap_yaw_deviation_deg(board_rotation_deg) == pytest.approx(safe_yaw_deg)


class TestToolPushEstimator:
    def test_first_increment_is_applied_in_full(self):
        estimator = ToolPushEstimator(alpha=0.5)

        estimator, accepted = estimator.observed(ToolPushCorrection(forward_m=-0.002, left_m=0.001))

        assert accepted is True
        assert estimator.correction == ToolPushCorrection(forward_m=-0.002, left_m=0.001)
        assert estimator.sample_count == 1

    def test_later_increments_use_alpha(self):
        estimator = ToolPushEstimator(alpha=0.5)
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=-0.002))

        updated, _ = estimator.observed(ToolPushCorrection(forward_m=-0.002, left_m=0.001))

        assert updated.correction == ToolPushCorrection(forward_m=-0.003, left_m=0.0005)
        assert updated.sample_count == 2
        assert estimator.correction == ToolPushCorrection(forward_m=-0.002)

    def test_outlier_is_rejected_without_mutation(self):
        estimator = ToolPushEstimator(reject_radius_m=0.01)

        updated, accepted = estimator.observed(ToolPushCorrection(forward_m=0.02))

        assert accepted is False
        assert updated is estimator

    def test_round_trip_serialization(self):
        estimator = ToolPushEstimator(alpha=0.3, reject_radius_m=0.01)
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=-0.002, left_m=0.001))

        restored = ToolPushEstimator.from_dict(estimator.to_dict())

        assert restored == estimator


class TestTransportRotation:
    """搬运旋转（复检角 − 抓取角）：纯诊断量，不进反馈回路（issue #268）。"""

    def test_execution_rotation_reference_is_pick_angle(self):
        assert transport_rotation_deg(recheck_angle_deg=2.0, pick_angle_deg=1.0) == pytest.approx(1.0)

    def test_square_symmetry_folds_90(self):
        assert transport_rotation_deg(recheck_angle_deg=91.0, pick_angle_deg=1.0) == pytest.approx(0.0)
        assert transport_rotation_deg(recheck_angle_deg=-88.5, pick_angle_deg=1.0) == pytest.approx(0.5)


class TestFrameYawError:
    """yaw 误差 = 复检块角 − 同托盘框角（块-框相对角，issue #268 学习反馈唯一口径）。"""

    def test_block_relative_to_tray_frame(self):
        assert frame_yaw_error_deg(recheck_angle_deg=3.0, tray_angle_deg=1.0) == pytest.approx(2.0)
        assert frame_yaw_error_deg(recheck_angle_deg=-2.0, tray_angle_deg=1.0) == pytest.approx(-3.0)

    def test_square_symmetry_folds_90(self):
        assert frame_yaw_error_deg(recheck_angle_deg=91.0, tray_angle_deg=1.0) == pytest.approx(0.0)
        assert frame_yaw_error_deg(recheck_angle_deg=-44.0, tray_angle_deg=2.0) == pytest.approx(44.0)

    def test_pick_angle_does_not_participate(self):
        """源区块的随机朝向（抓取角）不影响块-框误差：同一落点同一框角，读数唯一。"""
        assert frame_yaw_error_deg(recheck_angle_deg=-1.2, tray_angle_deg=0.4) == pytest.approx(-1.6)


class TestApplyWorldCompensation:
    """世界系补偿施加（issue #272）：与视觉复检测量同系——平移直接加，yaw 绕世界 z 左乘。

    旧实现（derive_compensation，法兰局部最右乘）在放置姿态法兰 z 与世界 z 反平行时
    yaw 施加方向反转，学习闭环正反馈发散（2026-08-07 上机实锤，每轮约 -1°）。
    """

    def test_world_translation_applied_directly(self):
        raw = _downward_pose(yaw_deg=-89.0)
        corrected = apply_world_compensation(raw, dx_m=0.002, dy_m=-0.0015, yaw_deg=0.0)
        assert corrected.x == pytest.approx(raw.x + 0.002, abs=1e-12)
        assert corrected.y == pytest.approx(raw.y - 0.0015, abs=1e-12)
        assert corrected.z == pytest.approx(raw.z, abs=1e-12)
        assert corrected.quaternion == pytest.approx(raw.quaternion, abs=1e-12)

    def test_yaw_rotates_flange_fixed_vector_counterclockwise_in_world(self):
        """符号回归（issue #272 核心）：放置姿态法兰 z 朝下时，施加 +γ 必须让
        法兰固连向量的世界方向绕世界 z 逆时针转 +γ（与视觉角度世界系逆时针正一致）。
        旧实现给出 −γ（方向反转），本测试正是当时 fake 姿态直立抓不到的盲区。
        """
        raw = _downward_pose(yaw_deg=-89.0)
        gamma = 2.0
        corrected = apply_world_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=gamma)
        before = _rotate_vector(raw.quaternion, (1.0, 0.0, 0.0))
        after = _rotate_vector(corrected.quaternion, (1.0, 0.0, 0.0))
        angle_before = math.degrees(math.atan2(before[1], before[0]))
        angle_after = math.degrees(math.atan2(after[1], after[0]))
        delta = (angle_after - angle_before + 180.0) % 360.0 - 180.0
        assert delta == pytest.approx(gamma, abs=1e-9)

    def test_yaw_left_multiplies_world_z_rotation(self):
        raw = _downward_pose(yaw_deg=-89.0)
        corrected = apply_world_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=1.5)
        half = math.radians(1.5) / 2.0
        rz_quat = (math.cos(half), 0.0, 0.0, math.sin(half))
        expected = _quaternion_multiply(rz_quat, raw.quaternion)
        assert corrected.quaternion == pytest.approx(expected, abs=1e-9)

    def test_verticality_axis_preserved(self):
        """Rz(γ)ẑ=ẑ 在世界系同样成立：吸盘轴向（姿态 z 轴）不变，垂直性校准不被破坏。"""
        raw = _downward_pose(yaw_deg=-89.0)
        corrected = apply_world_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=7.0)
        for axis in range(3):
            assert _approach_axis(raw)[axis] == pytest.approx(_approach_axis(corrected)[axis], abs=1e-9)

    def test_zero_deviation_is_identity(self):
        raw = _downward_pose()
        corrected = apply_world_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=0.0)
        assert corrected.x == pytest.approx(raw.x, abs=1e-12)
        assert corrected.y == pytest.approx(raw.y, abs=1e-12)
        assert corrected.z == pytest.approx(raw.z, abs=1e-12)
        assert corrected.quaternion == pytest.approx(raw.quaternion, abs=1e-12)


def _approach_axis(pose: RobotPose) -> tuple[float, float, float]:
    qw, qx, qy, qz = pose.quaternion
    return (
        2 * (qx * qz + qy * qw),
        2 * (qy * qz - qx * qw),
        1 - 2 * (qx * qx + qy * qy),
    )


class TestCompensationEstimator:
    def test_first_sample_sets_global_exactly_and_tray_residual_zero(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=0.002, dy_m=-0.001, yaw_deg=1.0))
        assert estimator.global_deviation() == CompensationDeviation(dx_m=0.002, dy_m=-0.001, yaw_deg=1.0)
        assert estimator.tray_deviation("T_RED") == CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=0.0)
        assert estimator.combined("T_RED") == CompensationDeviation(dx_m=0.002, dy_m=-0.001, yaw_deg=1.0)

    def test_repeated_samples_converge_to_constant_bias(self):
        """闭环收敛（issue #272 积分语义）：喂「残差负值」（应追加的修正增量），
        无静差收敛到物理偏置的负值。旧 EMA 语义把增量当绝对读数，稳态只剩一半偏置。"""
        estimator = CompensationEstimator(tray_alpha=0.5)
        bias = CompensationDeviation(dx_m=0.0025, dy_m=-0.0018, yaw_deg=0.9)
        for _ in range(30):
            total = estimator.combined("T_RED")
            residual = bias + total  # 闭环：残差 = 物理偏置 + 已施加补偿
            estimator, _ = estimator.observed("T_RED", CompensationDeviation() - residual)  # 喂残差负值（增量）
        total = estimator.combined("T_RED")
        assert total.dx_m == pytest.approx(-0.0025, abs=1e-4)
        assert total.dy_m == pytest.approx(0.0018, abs=1e-4)
        assert total.yaw_deg == pytest.approx(-0.9, abs=0.05)

    def test_tray_layer_captures_residual_after_global(self):
        """交错观测（会话每轮逐托盘各放一块的真实顺序）下双层闭环收敛到真分解。"""
        estimator = CompensationEstimator(tray_alpha=0.5)
        biases = {"T_RED": 0.003, "T_BLUE": 0.001}
        for _ in range(40):
            for tray, dx in biases.items():
                total = estimator.combined(tray)
                residual_dx = dx + total.dx_m
                estimator, _ = estimator.observed(tray, CompensationDeviation(dx_m=-residual_dx, dy_m=0.0, yaw_deg=0.0))
        assert estimator.global_deviation().dx_m == pytest.approx(-0.002, abs=2e-4)
        assert estimator.tray_deviation("T_RED").dx_m == pytest.approx(-0.001, abs=2e-4)
        assert estimator.tray_deviation("T_BLUE").dx_m == pytest.approx(0.001, abs=2e-4)
        assert estimator.combined("T_RED").dx_m == pytest.approx(-0.003, abs=2e-4)

    def test_outlier_rejected_and_experience_untouched(self):
        estimator = CompensationEstimator(tray_alpha=0.5, reject_radius_m=0.01)
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=-0.002, dy_m=0.0, yaw_deg=0.0))
        estimator, accepted = estimator.observed("T_RED", CompensationDeviation(dx_m=0.05, dy_m=0.0, yaw_deg=0.0))
        assert accepted is False
        assert estimator.global_deviation().dx_m == pytest.approx(-0.002, abs=1e-9)

    def test_observed_does_not_mutate_source(self):
        """誊写式入账（issue #308）：旧实例一个字不动，全系统没有涂改已生效账的工具。"""
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=-0.002))
        before = estimator
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=-0.002))
        assert before.combined("T_RED").dx_m == pytest.approx(-0.002)
        assert estimator.combined("T_RED").dx_m == pytest.approx(-0.003)

    def test_yaw_wraps_inside_estimator(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=89.0))
        assert estimator.global_deviation().yaw_deg == pytest.approx(-1.0)

    def test_round_trip_serialization(self):
        estimator = CompensationEstimator(tray_alpha=0.3)
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=0.001, dy_m=0.002, yaw_deg=1.2))
        estimator, _ = estimator.observed("T_BLUE", CompensationDeviation(dx_m=-0.001, dy_m=0.0, yaw_deg=-0.5))
        restored = CompensationEstimator.from_dict(estimator.to_dict())
        assert restored.global_deviation() == estimator.global_deviation()
        assert restored.tray_deviation("T_RED") == estimator.tray_deviation("T_RED")
        assert restored.tray_deviation("T_BLUE") == estimator.tray_deviation("T_BLUE")

    def test_empty_estimator_is_zero(self):
        estimator = CompensationEstimator()
        assert estimator.global_deviation() == CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=0.0)
        assert estimator.combined("T_YELLOW") == CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=0.0)

    def test_yaw_unmeasured_keeps_previous_estimate(self):
        """框角缺失的样本只积分 XY，yaw 通道保持既有估计（issue #268 降级路径）。"""
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator, _ = estimator.observed("T_RED", CompensationDeviation(dx_m=-0.002, dy_m=0.0, yaw_deg=-3.0))
        estimator, accepted = estimator.observed(
            "T_RED", CompensationDeviation(dx_m=-0.002, dy_m=0.0, yaw_deg=0.0), yaw_measured=False
        )
        assert accepted is True
        combined = estimator.combined("T_RED")
        assert combined.dx_m == pytest.approx(-0.003, abs=1e-9)  # 积分：-0.002 + 0.5·(-0.002)
        assert combined.yaw_deg == pytest.approx(-3.0, abs=1e-9)

    def test_yaw_unmeasured_first_sample_creates_tray_with_zero_yaw(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator, accepted = estimator.observed(
            "T_BLUE", CompensationDeviation(dx_m=0.001, dy_m=0.0, yaw_deg=0.0), yaw_measured=False
        )
        assert accepted is True
        combined = estimator.combined("T_BLUE")
        assert combined.dx_m == pytest.approx(0.001, abs=1e-9)
        assert combined.yaw_deg == pytest.approx(0.0, abs=1e-9)
