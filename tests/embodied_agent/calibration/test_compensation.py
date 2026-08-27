# SPDX-License-Identifier: Apache-2.0
"""放置自动补偿校正数学层（issue #265）：偏差口径、样本推导、世界系施加、单层共享 yaw 估计器。"""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError

import pytest

from embodied_agent.calibration.compensation.core import (
    SharedYawEstimator,
    ToolPushEstimator,
    frame_yaw_error_deg,
    transport_rotation_deg,
)
from embodied_agent.calibration.compensation.estimator import (
    REASON_GATE_SOFT,
    REASON_HARD_REJECT,
    IngestionReceipt,
)
from robot_protocol.compensation_math import (
    PlaceHeadingFrame,
    ToolPushCorrection,
    apply_world_compensation,
)
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose, quaternion_multiply, rotate_vector, rpy_to_quaternion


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

    def test_snaps_near_plus_minus_45_boundary(self):
        """±45° 边界 ±1e-9° 吸附带内一律吸附到 -45°，避免毛刺在两态间跳（issue #386）。"""
        assert wrap_yaw_deviation_deg(45.0 - 1e-10) == -45.0
        assert wrap_yaw_deviation_deg(45.0 + 1e-10) == -45.0
        assert wrap_yaw_deviation_deg(-45.0 + 1e-10) == -45.0

    def test_snaps_near_zero(self):
        """0° 附近 ±1e-12° 吸附带内吸附到恰好 0.0。"""
        assert wrap_yaw_deviation_deg(1e-13) == 0.0
        assert wrap_yaw_deviation_deg(-1e-13) == 0.0

    def test_no_snap_outside_snap_band(self):
        """吸附带外的输入保持原始折叠值，不被吸附。"""
        assert wrap_yaw_deviation_deg(45.0 - 1e-8) == pytest.approx(45.0 - 1e-8)
        assert wrap_yaw_deviation_deg(1e-10) == pytest.approx(1e-10)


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

        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=-0.002, left_m=0.001))

        assert receipt.accepted is True
        assert receipt.reason is None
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

        updated, receipt = estimator.observed(ToolPushCorrection(forward_m=0.02))

        assert receipt.accepted is False
        assert receipt.reason == REASON_HARD_REJECT
        assert updated is estimator

    def test_round_trip_serialization(self):
        estimator = ToolPushEstimator(alpha=0.3, reject_radius_m=0.01)
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=-0.002, left_m=0.001))

        restored = ToolPushEstimator.from_dict(estimator.to_dict())

        assert restored == estimator


class TestToolPushAdaptiveGate:
    """自适应幅值门（issue #547 闸③）：孤立尖峰拒收入账，同向连续超门判范式迁移快速重学。

    现场实锤（2026-08-19 会话回放）：板动后几何污染残差逐条仅 1~5mm（单样本 2cm 硬拒收
    全部放行），alpha 积分器无上限累积到 6.3mm。闸门在硬拒收之下再设一道：
    max(地板值 3mm, k×噪声 EMA)；首样本同样受闸（用户拍板）。
    """

    def test_first_sample_over_floor_is_gated(self):
        """首样本受闸门约束：4.5mm > 地板值 → 拒收并计入范式迁移待定链，不直接当基准。"""
        estimator = ToolPushEstimator()

        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.0045))

        assert receipt.accepted is False
        assert receipt.reason == REASON_GATE_SOFT
        assert estimator.correction.magnitude_m() == 0.0
        assert estimator.sample_count == 0

    def test_isolated_spike_gated_baseline_untouched(self):
        """干净基线下孤立 4mm 尖峰被拒；修正量与噪声尺度不变。"""
        estimator = ToolPushEstimator()
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=0.001))
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=-0.0005))
        before = estimator.correction

        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.004))

        assert receipt.accepted is False
        assert receipt.reason == REASON_GATE_SOFT
        assert estimator.correction == before

    def test_consistent_outliers_trigger_regime_shift(self):
        """连续 3 条同向超门增量 = 真实误差台阶：第三条触发范式迁移，均值全量追加入账（学得快）。"""
        estimator = ToolPushEstimator()
        for _ in range(2):
            estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.0045, left_m=-0.003))
            assert receipt.accepted is False
            assert receipt.reason == REASON_GATE_SOFT

        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.0045, left_m=-0.003))

        assert receipt.accepted is True
        assert receipt.reason is None
        assert estimator.correction.forward_m == pytest.approx(0.0045)
        assert estimator.correction.left_m == pytest.approx(-0.003)
        assert estimator.sample_count == 3

    def test_regime_shift_applies_chain_mean_not_last_increment(self):
        """非等幅连续同向超门（0.005/0.007/0.009）：范式迁移入账的是待定链均值 0.007，
        不是最后一条增量 0.009——「均值全量追加」语义的唯一真正断言（ADR 0020 闸③）。
        """
        estimator = ToolPushEstimator()
        for inc in (0.005, 0.007, 0.009):
            estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=inc))
        assert receipt.accepted is True
        assert estimator.correction.forward_m == pytest.approx(0.007)  # (0.005+0.007+0.009)/3
        assert estimator.sample_count == 3

    def test_regime_shift_stacks_on_existing_correction(self):
        """增量语义保持：既有修正 2mm（ema 2mm、软门 6mm）上发生 +8mm 范式迁移 → 合成 10mm。"""
        estimator = ToolPushEstimator()
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=0.002))
        for _ in range(3):
            estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.008))
        assert receipt.accepted is True

        assert estimator.correction.forward_m == pytest.approx(0.010)

    def test_direction_flip_resets_streak(self):
        """超门增量方向反转（夹角 >45°）→ 待定链清零重计，不触发迁移。"""
        estimator = ToolPushEstimator()
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=0.005))
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=0.005))
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=-0.005))  # 反转：链清零重计为 1

        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=-0.005))
        assert receipt.accepted is False  # 新链仅 2 条
        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=-0.005))
        assert receipt.accepted is True  # 第三条同向 → 迁移

    def test_hard_reject_clears_streak(self):
        """cm 级硬拒收（几何/检测事故）作废待定链——事故残差不参与范式迁移判据。"""
        estimator = ToolPushEstimator()
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=0.005))
        estimator, _ = estimator.observed(ToolPushCorrection(forward_m=0.005))

        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.05))
        assert receipt.accepted is False
        assert receipt.reason == REASON_HARD_REJECT
        estimator, receipt = estimator.observed(ToolPushCorrection(forward_m=0.005))
        assert receipt.accepted is False  # 链已清零，这是新链第 1 条
        assert receipt.reason == REASON_GATE_SOFT


class TestIngestionReceipt:
    """入账回执（ADR 0021）：两通道统一返回「新实例 + 回执」，回执表达是否入账及拒收原因。"""

    def test_receipt_is_frozen_value(self):
        receipt = IngestionReceipt(accepted=False, reason="gate_soft")
        with pytest.raises(FrozenInstanceError):
            receipt.accepted = True

    def test_yaw_channel_always_accepted(self):
        _, receipt = SharedYawEstimator().observed(-1.0)
        assert receipt.accepted is True
        assert receipt.reason is None

    def test_reason_vocabulary_stable_for_tool_push(self):
        _, gate_receipt = ToolPushEstimator().observed(ToolPushCorrection(forward_m=0.0045))
        assert gate_receipt.reason == REASON_GATE_SOFT
        _, hard_receipt = ToolPushEstimator().observed(ToolPushCorrection(forward_m=0.05))
        assert hard_receipt.reason == REASON_HARD_REJECT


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
        before = rotate_vector(raw.quaternion, (1.0, 0.0, 0.0))
        after = rotate_vector(corrected.quaternion, (1.0, 0.0, 0.0))
        angle_before = math.degrees(math.atan2(before[1], before[0]))
        angle_after = math.degrees(math.atan2(after[1], after[0]))
        delta = (angle_after - angle_before + 180.0) % 360.0 - 180.0
        assert delta == pytest.approx(gamma, abs=1e-9)

    def test_yaw_left_multiplies_world_z_rotation(self):
        raw = _downward_pose(yaw_deg=-89.0)
        corrected = apply_world_compensation(raw, dx_m=0.0, dy_m=0.0, yaw_deg=1.5)
        half = math.radians(1.5) / 2.0
        rz_quat = (math.cos(half), 0.0, 0.0, math.sin(half))
        expected = quaternion_multiply(rz_quat, raw.quaternion)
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


class TestSharedYawEstimator:
    """单层共享 yaw 积分估计器（issue #331，ADR 0013）。"""

    def test_first_sample_sets_value_exactly(self):
        estimator, receipt = SharedYawEstimator().observed(-1.4)
        assert receipt.accepted is True
        assert receipt.reason is None
        assert estimator.yaw_deg == pytest.approx(-1.4)
        assert estimator.sample_count == 1

    def test_repeated_samples_converge_to_constant_bias(self):
        """闭环收敛（issue #272 积分语义）：喂「残差负值」增量，无静差收敛到物理偏置负值。"""
        estimator = SharedYawEstimator()
        bias_deg = 0.9
        for _ in range(30):
            residual = bias_deg + estimator.yaw_deg  # 闭环：残差 = 物理偏置 + 已施加补偿
            estimator, _ = estimator.observed(-residual)
        assert estimator.yaw_deg == pytest.approx(-0.9, abs=0.05)

    def test_yaw_wraps_inside_estimator(self):
        estimator, _ = SharedYawEstimator().observed(89.0)
        assert estimator.yaw_deg == pytest.approx(-1.0)

    def test_observed_returns_new_instance(self):
        estimator, _ = SharedYawEstimator().observed(-0.6)
        before = estimator
        estimator, _ = estimator.observed(-0.6)
        assert before.yaw_deg == pytest.approx(-0.6)
        assert estimator.yaw_deg == pytest.approx(-0.9)
        assert before.sample_count == 1
        assert estimator.sample_count == 2

    def test_round_trip_serialization(self):
        estimator, _ = SharedYawEstimator(alpha=0.3).observed(1.2)
        restored = SharedYawEstimator.from_dict(estimator.to_dict())
        assert restored == estimator
