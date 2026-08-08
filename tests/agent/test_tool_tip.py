"""工具尖点标定求解器测试（issue #291）：多姿态压点反解法兰系杯尖向量。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from embodied_agent.calibration.placement import _rotate_vector
from embodied_agent.calibration.tool_tip import (
    MIN_TIP_PRESSES,
    ToolTipSolveError,
    solve_tool_tip,
    tip_offset_world,
)
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion

TIP_TRUE = (0.008, -0.005, -0.15)  # 法兰系杯尖向量真值（米）
POINT_TRUE = (0.5, 0.3, 0.02)  # 尖点世界坐标真值（米）


def _press_pose(rx_deg: float, ry_deg: float, rz_deg: float, *, noise_m: float = 0.0, seed: int = 0) -> RobotPose:
    """以指定姿态压尖点：法兰位置 = p − R·t̄（+可选噪声）。"""
    quaternion = rpy_to_quaternion(math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg))
    offset = _rotate_vector(quaternion, TIP_TRUE)
    rng = np.random.default_rng(seed)
    noise = rng.normal(0.0, noise_m, 3) if noise_m > 0.0 else (0.0, 0.0, 0.0)
    return RobotPose(
        x=POINT_TRUE[0] - offset[0] + noise[0],
        y=POINT_TRUE[1] - offset[1] + noise[1],
        z=POINT_TRUE[2] - offset[2] + noise[2],
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


def _diverse_presses(**kwargs) -> list[RobotPose]:
    """roll/pitch 各甩 ±15° 的四压点集（姿态充分多样）。"""
    attitudes = [(180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0)]
    return [_press_pose(rx, ry, rz, seed=index, **kwargs) for index, (rx, ry, rz) in enumerate(attitudes)]


class TestSolveToolTip:
    def test_recovers_known_tip_exactly(self):
        """无噪声四压点：t̄ 与尖点坐标精确反解，残差为零。"""
        result = solve_tool_tip(_diverse_presses())
        assert result.tool_tip == pytest.approx(TIP_TRUE, abs=1e-9)
        assert result.point == pytest.approx(POINT_TRUE, abs=1e-9)
        assert result.residual_rms_mm == pytest.approx(0.0, abs=1e-9)
        assert result.presses == 4

    def test_recovers_known_tip_with_noise(self):
        """GETPOSE 0.1mm 级噪声下 t̄ 误差仍在毫米内。"""
        result = solve_tool_tip(_diverse_presses(noise_m=0.0001))
        assert result.tool_tip == pytest.approx(TIP_TRUE, abs=0.001)
        assert result.residual_rms_mm < 1.0

    def test_fewer_than_min_presses_rejected(self):
        """压点不足直接拒解。"""
        with pytest.raises(ToolTipSolveError, match="至少需要"):
            solve_tool_tip(_diverse_presses()[: MIN_TIP_PRESSES - 1])

    def test_identical_attitudes_rejected(self):
        """近似同姿态压点集奇异：拒解并指路 roll/pitch 姿态变化。"""
        poses = [_press_pose(180.0, 0.0, -90.0) for _ in range(3)]
        with pytest.raises(ToolTipSolveError, match="姿态差异不足"):
            solve_tool_tip(poses)

    def test_yaw_only_diversity_rejected(self):
        """纯 yaw 多样性保 ẑ：t̄ 轴向分量不可解，拒解。"""
        poses = [_press_pose(180.0, 0.0, rz) for rz in (-90.0, 0.0, 90.0)]
        with pytest.raises(ToolTipSolveError, match="姿态差异不足"):
            solve_tool_tip(poses)

    def test_junk_press_rejected_by_residual(self):
        """一点没压准（偏 10mm）→ 残差超限拒解。"""
        poses = _diverse_presses()
        junk = poses[2]
        poses[2] = RobotPose(x=junk.x + 0.01, y=junk.y, z=junk.z, qw=junk.qw, qx=junk.qx, qy=junk.qy, qz=junk.qz)
        with pytest.raises(ToolTipSolveError, match="残差"):
            solve_tool_tip(poses)


class TestTipOffsetWorld:
    def test_vertical_tool_points_down(self):
        """杯轴垂直姿态下（t̄ 纯 -z）世界偏移为零——anchor 无补偿正是垂直杯情形。"""
        quaternion = rpy_to_quaternion(math.pi, 0.0, 0.0)
        offset = tip_offset_world(quaternion, (0.0, 0.0, -0.15))
        assert offset[:2] == pytest.approx((0.0, 0.0), abs=1e-12)
        assert offset[2] == pytest.approx(0.15, abs=1e-12)  # rx=180° 法兰 -z 朝世界 +z 上方
