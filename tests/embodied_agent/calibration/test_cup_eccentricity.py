# SPDX-License-Identifier: Apache-2.0
"""杯尖双触解算（issue #658；#735 迁到 calibration/tool/）纯数学单测：已知偏心合成两触位姿 → 解算精确恢复；
四类守卫（yaw 间隔/姿态一致/z 一致/幅值上限）逐一拒收。"""

from __future__ import annotations

import math

import pytest

from embodied_agent.calibration.tool.math import (
    MAX_ECCENTRICITY_M,
    CupEccentricityError,
    solve_cup_eccentricity,
)
from robot_protocol.pose import RobotPose, rpy_to_quaternion

# 下视姿态族（rx≈π 翻转由 rx 承载）
RX = math.pi
RY = 0.0
P = (0.496, -0.302)  # 物理接触点（米）
TOUCH_Z = 0.0988


def _touch_pose(rz: float, w: tuple[float, float], *, z: float = TOUCH_Z, rx: float = RX, ry: float = RY) -> RobotPose:
    """按生产口径合成触摸位姿：F = P − Rz(rz)·w（xy），姿态 = rpy(rx, ry, rz)。"""
    qw, qx, qy, qz = rpy_to_quaternion(rx, ry, rz)
    return RobotPose(
        x=P[0] - (math.cos(rz) * w[0] - math.sin(rz) * w[1]),
        y=P[1] - (math.sin(rz) * w[0] + math.cos(rz) * w[1]),
        z=z,
        qw=qw,
        qx=qx,
        qy=qy,
        qz=qz,
    )


class TestSolveCupEccentricity:
    def test_recovers_known_eccentricity(self):
        w_true = (0.0042, -0.0028)
        rz_ref = math.radians(-90.0)  # 观察位 rz（真机约定 −90°）
        touch_pos = _touch_pose(rz_ref + math.radians(45.0), w_true)
        touch_neg = _touch_pose(rz_ref - math.radians(45.0), w_true)
        w = solve_cup_eccentricity(touch_pos, touch_neg)
        assert w == pytest.approx(w_true, abs=1e-12)

    def test_recovers_at_other_reference_and_direction(self):
        w_true = (-0.0015, 0.0061)
        rz_ref = math.radians(30.0)
        touch_pos = _touch_pose(rz_ref + math.radians(45.0), w_true)
        touch_neg = _touch_pose(rz_ref - math.radians(45.0), w_true)
        assert solve_cup_eccentricity(touch_pos, touch_neg) == pytest.approx(w_true, abs=1e-12)

    def test_zero_eccentricity_recovers_zero(self):
        rz_ref = math.radians(-90.0)
        touch_pos = _touch_pose(rz_ref + math.radians(45.0), (0.0, 0.0))
        touch_neg = _touch_pose(rz_ref - math.radians(45.0), (0.0, 0.0))
        assert solve_cup_eccentricity(touch_pos, touch_neg) == pytest.approx((0.0, 0.0), abs=1e-12)

    def test_yaw_separation_guard(self):
        w = (0.004, 0.0)
        touch_a = _touch_pose(math.radians(-70.0), w)
        touch_b = _touch_pose(math.radians(-40.0), w)  # 间隔仅 30°
        with pytest.raises(CupEccentricityError, match="yaw 间隔"):
            solve_cup_eccentricity(touch_a, touch_b)

    def test_tilt_consistency_guard(self):
        w = (0.004, 0.0)
        touch_a = _touch_pose(math.radians(-45.0), w)
        touch_b = _touch_pose(math.radians(45.0), w, rx=RX + math.radians(3.0))  # Δrx 3°
        with pytest.raises(CupEccentricityError, match="倾斜不一致"):
            solve_cup_eccentricity(touch_a, touch_b)

    def test_z_consistency_guard(self):
        w = (0.004, 0.0)
        touch_a = _touch_pose(math.radians(-45.0), w)
        touch_b = _touch_pose(math.radians(45.0), w, z=TOUCH_Z - 0.004)  # z 差 4mm
        with pytest.raises(CupEccentricityError, match="z 不一致"):
            solve_cup_eccentricity(touch_a, touch_b)

    def test_magnitude_guard(self):
        w_big = (MAX_ECCENTRICITY_M * (1 + 1e-6), 0.0)  # 确定超上限（生产语义 |w| ≤ 上限合法，严格大于才拒收）
        touch_a = _touch_pose(math.radians(-45.0), w_big)
        touch_b = _touch_pose(math.radians(45.0), w_big)
        with pytest.raises(CupEccentricityError, match="超物理上限"):
            solve_cup_eccentricity(touch_a, touch_b)

    def test_magnitude_just_below_limit_passes(self):
        """贴上限合法：生产守卫严格 magnitude > MAX 才拒收（issue #1838）。

        恰等于 MAX 的真值经合成-解算链有 ulp 级（~1e-16 相对）舍入漂移、方向随
        运算次序不定，不可经该链稳定构造「恰等上限」；以漂移带远外的
        MAX*(1-1e-9) 锁「贴上限不拒收并精确恢复」的正路径契约。
        """
        w_edge = (MAX_ECCENTRICITY_M * (1 - 1e-9), 0.0)
        touch_a = _touch_pose(math.radians(-45.0), w_edge)
        touch_b = _touch_pose(math.radians(45.0), w_edge)
        assert solve_cup_eccentricity(touch_a, touch_b) == pytest.approx(w_edge, abs=1e-12)
