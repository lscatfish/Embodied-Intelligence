# SPDX-License-Identifier: Apache-2.0
"""homography/reachability 纯函数直测（issue #632）。

红灯场景是 2026-08-21 现场事故的逐位复刻：target_area_obs 观察位 + anchor
0.0943m + 步长 40mm 下，档 3 点 1（grid3x3 最远角）距基座 0.9007m，超出
AUBO-i5 工作半径 0.8865m——真机连续 42 次 IK_FAIL 的目标点。
"""

from __future__ import annotations

import pytest

from embodied_agent.calibration.homography.grid_shapes import resolve_shape
from embodied_agent.calibration.homography.reachability import (
    AUBO_I5_WORK_RADIUS_M,
    SWEEP_REACH_MARGIN_M,
    describe_gate_failure,
    describe_save_warning,
    find_unreachable,
    max_grid_step_mm,
    parse_tier_raises,
    tier_step_m,
)
from robot_protocol.limits import AUBO_I5_WORK_RADIUS_M as PROTOCOL_RADIUS
from robot_protocol.pose import RobotPose

# ─── 现场事故几何（runtime_config/waypoints.json target_area_obs + 日志 anchor）───

INCIDENT_OBS = RobotPose(-0.589219, -0.278241, 0.440336, 0.00053, 0.706816, -0.707397, -0.000416)
INCIDENT_ANCHOR_Z = 0.0943
INCIDENT_STEP_MM = 40.0
RAISES = (0.0, 0.05, 0.10)
SHAPE = resolve_shape("grid3x3")


class TestConstantSingleSource:
    def test_radius_reexport_matches_protocol(self):
        """homography/reachability 再导出的半径常量与 robot_protocol 单一来源一致。"""
        assert AUBO_I5_WORK_RADIUS_M == PROTOCOL_RADIUS == 0.8865


class TestParseTierRaises:
    def test_valid_dedup_sorted(self):
        assert parse_tier_raises("0.10, 0.0,0.05,0.05") == (0.0, 0.05, 0.10)

    def test_single_tier_rejected(self):
        with pytest.raises(ValueError, match="至少需要 2 档"):
            parse_tier_raises("0.0")

    def test_nonzero_first_tier_rejected(self):
        with pytest.raises(ValueError, match="第 0 档"):
            parse_tier_raises("0.02,0.05")

    def test_garbage_rejected(self):
        with pytest.raises(ValueError, match="解析失败"):
            parse_tier_raises("abc")


class TestTierStepM:
    def test_tier0_is_base_step(self):
        assert tier_step_m(40.0, 0.440336, 0.0943, RAISES, 0) == pytest.approx(0.040)

    def test_incident_tier3_scale(self):
        """现场档 3 步长 51.6mm（放大系数 0.4460/0.3460 ≈ 1.289）。"""
        assert tier_step_m(40.0, 0.440336, 0.0943, RAISES, 2) == pytest.approx(0.05156, abs=1e-4)

    def test_fixed_scale_override(self):
        assert tier_step_m(40.0, 0.440336, 0.0943, RAISES, 2, scale=2.0) == pytest.approx(0.080)


class TestFindUnreachable:
    def test_incident_flags_exactly_tier3_corners(self):
        """现场几何红灯：档 3 点 1（0.9007m）与贴边界点 4（0.8832m）被拦，其余 25 点可达。"""
        violations = find_unreachable(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        assert [(v.tier_index, v.point_index) for v in violations] == [(2, 0), (2, 5)]  # 蛇形序：(−1,0) 档内序号 5
        worst = violations[0]
        assert (worst.x, worst.y, worst.z) == pytest.approx((-0.6408, -0.3298, 0.540336), abs=2e-4)
        assert worst.distance_m == pytest.approx(0.9007, abs=2e-4)

    def test_retaught_closer_obs_is_green(self):
        """观察位往基座方向重示教 5cm 后全部可达。"""
        obs = RobotPose(-0.539219, -0.278241, 0.440336, *INCIDENT_OBS.quaternion)
        assert (
            find_unreachable(obs, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE) == []
        )

    def test_obs_beyond_radius_flags_even_at_zero_step(self):
        obs = RobotPose(-0.75, -0.40, 0.55, *INCIDENT_OBS.quaternion)
        assert find_unreachable(obs, INCIDENT_ANCHOR_Z, grid_step_mm=0.0, raises_m=RAISES, shape=SHAPE)


class TestMaxGridStepMm:
    def test_incident_max_step(self):
        """现场几何下全档可达的最大步长约 22.6mm（档 3 最远角为约束）。"""
        result = max_grid_step_mm(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        assert result == pytest.approx(22.6, abs=0.5)

    def test_none_when_obs_unreachable(self):
        obs = RobotPose(-0.75, -0.40, 0.55, *INCIDENT_OBS.quaternion)
        assert (
            max_grid_step_mm(obs, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE)
            is None
        )

    def test_max_step_actually_reachable(self):
        """按返回的最大步长逐点判定应恰好无越界（边界自洽）。"""
        step = max_grid_step_mm(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        assert find_unreachable(INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=step, raises_m=RAISES, shape=SHAPE) == []


class TestDualStep:
    """双步长（issue #670 期 2 可变长宽比）：Y 独立步长的判定与同比缩放。"""

    def test_wider_y_flags_more_points(self):
        """Y 步长加大 → 新增越界点全部落在 Y 向边行（X 不变部分不新增）。"""
        base = find_unreachable(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        wider = find_unreachable(
            INCIDENT_OBS,
            INCIDENT_ANCHOR_Z,
            grid_step_mm=INCIDENT_STEP_MM,
            grid_step_y_mm=80.0,
            raises_m=RAISES,
            shape=SHAPE,
        )
        base_keys = {(v.tier_index, v.point_index) for v in base}
        wider_keys = {(v.tier_index, v.point_index) for v in wider}
        assert wider_keys > base_keys  # 新增越界
        # 新增点全在 Y 向边行（行优先 3×3 中行 index 3..5 不受 Y 步长影响）
        assert all(index // 3 != 1 for _tier, index in wider_keys - base_keys)

    def test_dual_step_max_scales_proportionally(self):
        """max_grid_step_mm 双步长按 Y/X 比例同比缩放：返回的 X 上确界下逐点无越界。"""
        step = max_grid_step_mm(
            INCIDENT_OBS,
            INCIDENT_ANCHOR_Z,
            grid_step_mm=INCIDENT_STEP_MM,
            grid_step_y_mm=60.0,
            raises_m=RAISES,
            shape=SHAPE,
        )
        assert step is not None
        assert (
            find_unreachable(
                INCIDENT_OBS,
                INCIDENT_ANCHOR_Z,
                grid_step_mm=step,
                grid_step_y_mm=step * 60.0 / INCIDENT_STEP_MM,
                raises_m=RAISES,
                shape=SHAPE,
            )
            == []
        )

    def test_equal_steps_match_single_step(self):
        """grid_step_y_mm 缺省/等于 X：与旧单步长语义逐位一致。"""
        legacy = max_grid_step_mm(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        explicit = max_grid_step_mm(
            INCIDENT_OBS,
            INCIDENT_ANCHOR_Z,
            grid_step_mm=INCIDENT_STEP_MM,
            grid_step_y_mm=INCIDENT_STEP_MM,
            raises_m=RAISES,
            shape=SHAPE,
        )
        assert legacy == explicit


class TestMessages:
    def test_gate_failure_mentions_max_step_and_recovery(self):
        violations = find_unreachable(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        step = max_grid_step_mm(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        message = describe_gate_failure(
            violations, waypoint="target_area_obs", grid_step_mm=INCIDENT_STEP_MM, max_step_mm=step
        )
        assert "工作半径" in message
        assert "档3 点1" in message
        assert "0.9007" in message
        assert f"最大可用值约 {step:.0f}mm" in message
        assert "取消并重开会话" in message  # #734：anchor 由 start 前置记录，不再有会话内重新 anchor

    def test_gate_failure_obs_unreachable(self):
        obs = RobotPose(-0.75, -0.40, 0.55, *INCIDENT_OBS.quaternion)
        violations = find_unreachable(
            obs, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        message = describe_gate_failure(
            violations, waypoint="target_area_obs", grid_step_mm=INCIDENT_STEP_MM, max_step_mm=None
        )
        assert "任何步长都不可扫" in message

    def test_save_warning_is_advisory(self):
        violations = find_unreachable(
            INCIDENT_OBS, INCIDENT_ANCHOR_Z, grid_step_mm=INCIDENT_STEP_MM, raises_m=RAISES, shape=SHAPE
        )
        message = describe_save_warning(violations, anchor_z=INCIDENT_ANCHOR_Z, max_step_mm=22.6)
        assert "可能超出" in message
        assert "仅供参考" in message
        assert f"{SWEEP_REACH_MARGIN_M * 1000:.0f}mm 余量" in message
