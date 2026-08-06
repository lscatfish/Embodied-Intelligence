"""放置自动补偿校正数学层（issue #265）：偏差口径、样本推导、串联合成、双层递推估计器。"""

from __future__ import annotations

import math

import pytest

from embodied_agent.calibration.compensation import (
    CompensationDeviation,
    CompensationEstimator,
    compose_place_corrections,
    derive_compensation,
    frame_yaw_error_deg,
    transport_rotation_deg,
    wrap_yaw_deviation_deg,
)
from embodied_agent.calibration.placement import RigidCorrection, apply_correction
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


class TestDeriveCompensation:
    def test_world_deviation_maps_into_flange_frame(self):
        raw = _downward_pose(yaw_deg=0.0)  # π pitch：世界 +X 偏差在法兰系为 -X
        correction = derive_compensation(raw, dx_m=0.002, dy_m=0.0, yaw_deg=0.0)
        assert correction.translation == pytest.approx((-0.002, 0.0, 0.0), abs=1e-12)
        corrected = apply_correction(raw, correction)
        assert corrected.x == pytest.approx(raw.x + 0.002, abs=1e-9)
        assert corrected.y == pytest.approx(raw.y, abs=1e-9)
        assert corrected.z == pytest.approx(raw.z, abs=1e-9)

    def test_round_trip_world_deviation_reproduced(self):
        """推导的自洽性：任意 raw 姿态下，施加修正后世界 XY 恰好偏移 (dx, dy)。"""
        raw = _downward_pose(yaw_deg=-89.08)
        for dx, dy in ((0.002, 0.0), (0.0, 0.0015), (-0.001, -0.002)):
            corrected = apply_correction(raw, derive_compensation(raw, dx_m=dx, dy_m=dy, yaw_deg=0.0))
            assert corrected.x == pytest.approx(raw.x + dx, abs=1e-9)
            assert corrected.y == pytest.approx(raw.y + dy, abs=1e-9)

    def test_z_unchanged_and_yaw_rightmost(self):
        raw = _downward_pose(yaw_deg=-89.0)
        correction = derive_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=1.5)
        corrected = apply_correction(raw, correction)
        assert corrected.z == pytest.approx(raw.z, abs=1e-9)
        # π pitch 下欧拉 yaw 提取不直观，直接比四元数：期望 = raw ∘ Rz(1.5°)
        half = math.radians(1.5) / 2.0
        rz_quat = (math.cos(half), 0.0, 0.0, math.sin(half))
        qw, qx, qy, qz = raw.quaternion
        expected = (
            qw * rz_quat[0] - qz * rz_quat[3],
            qx * rz_quat[0] + qy * rz_quat[3],
            qy * rz_quat[0] - qx * rz_quat[3],
            qz * rz_quat[0] + qw * rz_quat[3],
        )
        assert corrected.quaternion == pytest.approx(expected, abs=1e-9)

    def test_yaw_invariance_of_approach_axis(self):
        """纯 yaw 修正最右乘：吸盘轴向（姿态 z 轴）不变——垂直性校准不被破坏。"""
        raw = _downward_pose(yaw_deg=-89.0)
        base = apply_correction(raw, RigidCorrection())
        corrected = apply_correction(raw, derive_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=7.0))
        for axis in range(3):
            assert _approach_axis(base)[axis] == pytest.approx(_approach_axis(corrected)[axis], abs=1e-9)

    def test_zero_deviation_gives_identity(self):
        raw = _downward_pose()
        correction = derive_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=0.0)
        assert correction.distance_m == pytest.approx(0.0, abs=1e-12)
        assert correction.angle_deg == pytest.approx(0.0, abs=1e-9)


def _approach_axis(pose: RobotPose) -> tuple[float, float, float]:
    qw, qx, qy, qz = pose.quaternion
    return (
        2 * (qx * qz + qy * qw),
        2 * (qy * qz - qx * qw),
        1 - 2 * (qx * qx + qy * qy),
    )


class TestComposePlaceCorrections:
    def test_serial_order_raw_then_mean_then_layers(self):
        raw = _downward_pose()
        dt = RigidCorrection(translation=(0.001, 0.0, 0.0))
        ca = RigidCorrection(translation=(0.0, 0.002, 0.0))
        cb = RigidCorrection(translation=(0.0, 0.0, 0.0005))
        composed = compose_place_corrections(raw, dt, ca, cb)
        expected = apply_correction(apply_correction(apply_correction(raw, dt), ca), cb)
        assert (composed.x, composed.y, composed.z) == pytest.approx((expected.x, expected.y, expected.z), abs=1e-12)
        assert composed.quaternion == pytest.approx(expected.quaternion, abs=1e-12)

    def test_none_layers_behave_as_identity(self):
        raw = _downward_pose()
        dt = RigidCorrection(translation=(0.001, 0.002, 0.0))
        composed = compose_place_corrections(raw, dt, None, None)
        expected = apply_correction(raw, dt)
        assert (composed.x, composed.y, composed.z) == pytest.approx((expected.x, expected.y, expected.z), abs=1e-12)


class TestCompensationEstimator:
    def test_first_sample_sets_global_exactly_and_tray_residual_zero(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator.observe("T_RED", CompensationDeviation(dx_m=0.002, dy_m=-0.001, yaw_deg=1.0))
        assert estimator.global_deviation() == CompensationDeviation(dx_m=0.002, dy_m=-0.001, yaw_deg=1.0)
        assert estimator.tray_deviation("T_RED") == CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=0.0)
        assert estimator.combined("T_RED") == CompensationDeviation(dx_m=0.002, dy_m=-0.001, yaw_deg=1.0)

    def test_repeated_samples_converge_to_constant_bias(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        bias = CompensationDeviation(dx_m=0.0025, dy_m=-0.0018, yaw_deg=0.9)
        for _ in range(30):
            estimator.observe("T_RED", bias)
        total = estimator.combined("T_RED")
        assert total.dx_m == pytest.approx(0.0025, abs=1e-4)
        assert total.dy_m == pytest.approx(-0.0018, abs=1e-4)
        assert total.yaw_deg == pytest.approx(0.9, abs=0.05)

    def test_tray_layer_captures_residual_after_global(self):
        """交错观测（会话每轮逐托盘各放一块的真实顺序）下双层收敛到真分解。"""
        estimator = CompensationEstimator(tray_alpha=0.5)
        biases = {"T_RED": 0.003, "T_BLUE": 0.001}
        for _ in range(40):
            for tray, dx in biases.items():
                estimator.observe(tray, CompensationDeviation(dx_m=dx, dy_m=0.0, yaw_deg=0.0))
        assert estimator.global_deviation().dx_m == pytest.approx(0.002, abs=2e-4)
        assert estimator.tray_deviation("T_RED").dx_m == pytest.approx(0.001, abs=2e-4)
        assert estimator.tray_deviation("T_BLUE").dx_m == pytest.approx(-0.001, abs=2e-4)
        assert estimator.combined("T_RED").dx_m == pytest.approx(0.003, abs=2e-4)

    def test_outlier_rejected_and_experience_untouched(self):
        estimator = CompensationEstimator(tray_alpha=0.5, reject_radius_m=0.01)
        for _ in range(3):
            estimator.observe("T_RED", CompensationDeviation(dx_m=0.002, dy_m=0.0, yaw_deg=0.0))
        accepted = estimator.observe("T_RED", CompensationDeviation(dx_m=0.05, dy_m=0.0, yaw_deg=0.0))
        assert accepted is False
        assert estimator.global_deviation().dx_m == pytest.approx(0.002, abs=1e-9)

    def test_yaw_wraps_inside_estimator(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator.observe("T_RED", CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=89.0))
        assert estimator.global_deviation().yaw_deg == pytest.approx(-1.0)

    def test_round_trip_serialization(self):
        estimator = CompensationEstimator(tray_alpha=0.3)
        estimator.observe("T_RED", CompensationDeviation(dx_m=0.001, dy_m=0.002, yaw_deg=1.2))
        estimator.observe("T_BLUE", CompensationDeviation(dx_m=-0.001, dy_m=0.0, yaw_deg=-0.5))
        restored = CompensationEstimator.from_dict(estimator.to_dict())
        assert restored.global_deviation() == estimator.global_deviation()
        assert restored.tray_deviation("T_RED") == estimator.tray_deviation("T_RED")
        assert restored.tray_deviation("T_BLUE") == estimator.tray_deviation("T_BLUE")

    def test_empty_estimator_is_zero(self):
        estimator = CompensationEstimator()
        assert estimator.global_deviation() == CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=0.0)
        assert estimator.combined("T_YELLOW") == CompensationDeviation(dx_m=0.0, dy_m=0.0, yaw_deg=0.0)

    def test_yaw_unmeasured_keeps_previous_estimate(self):
        """框角缺失的样本只更新 XY，yaw 通道保持既有估计（issue #268 降级路径）。"""
        estimator = CompensationEstimator(tray_alpha=0.5)
        estimator.observe("T_RED", CompensationDeviation(dx_m=0.002, dy_m=0.0, yaw_deg=3.0))
        accepted = estimator.observe(
            "T_RED", CompensationDeviation(dx_m=0.004, dy_m=0.0, yaw_deg=0.0), yaw_measured=False
        )
        assert accepted is True
        combined = estimator.combined("T_RED")
        assert combined.dx_m == pytest.approx(0.003, abs=1e-9)
        assert combined.yaw_deg == pytest.approx(3.0, abs=1e-9)

    def test_yaw_unmeasured_first_sample_creates_tray_with_zero_yaw(self):
        estimator = CompensationEstimator(tray_alpha=0.5)
        accepted = estimator.observe(
            "T_BLUE", CompensationDeviation(dx_m=0.001, dy_m=0.0, yaw_deg=0.0), yaw_measured=False
        )
        assert accepted is True
        combined = estimator.combined("T_BLUE")
        assert combined.dx_m == pytest.approx(0.001, abs=1e-9)
        assert combined.yaw_deg == pytest.approx(0.0, abs=1e-9)
