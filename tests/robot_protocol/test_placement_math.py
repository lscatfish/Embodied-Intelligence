# SPDX-License-Identifier: Apache-2.0
"""placement_math 规范角原语 L0：4 角点 → 世界系规范角（度，[-45°, 45°)）。

canonical_angle_from_corners（issue #261/#386/#717：mod 90 折叠 + 4θ 圆平均）
是 GlobalCameraModel 角解算与板位姿框角共用的底座数学，此处单点锁定
（原锁在 vision/test_opencv_tracer 的 HomographyModel 用例族，随该孤儿模块
退役下沉至本层，角点改为直接以世界系坐标喂入）。
"""

from __future__ import annotations

import math

import numpy as np

from robot_protocol.placement_math import canonical_angle_from_corners


def _square_corners(center, side, angle_deg, start_corner=0):
    """旋转正方形的 4 角点（角点绕圈排序）。

    start_corner 平移角点起点，模拟 minAreaRect w/h 交换后"第一条边"跳 90°。
    """
    cx, cy = center
    r = side / 2
    pts = [
        (
            cx + r * math.cos(math.radians(angle_deg + 45 + 90 * k)),
            cy + r * math.sin(math.radians(angle_deg + 45 + 90 * k)),
        )
        for k in range(4)
    ]
    return pts[start_corner:] + pts[:start_corner]


_CENTER = (320.0, 240.0)
_SIDE = 60.0


def test_axis_aligned_is_zero():
    """正方形角点（无旋转）：规范角必须输出 0（不再容许 90° 等价读数）。"""
    corners = [(300, 220), (360, 220), (360, 280), (300, 280)]
    assert abs(canonical_angle_from_corners(corners)) < 1e-6


def test_wh_flip_invariant():
    """w/h 交换（角点起点平移一格 = 第一条边跳 90°）输出必须不变——掷硬币被消灭。"""
    for angle in (0.0, 15.0, 30.0, 44.0, -20.0, -44.0):
        base = canonical_angle_from_corners(_square_corners(_CENTER, _SIDE, angle, start_corner=0))
        for start in (1, 2, 3):
            flipped = canonical_angle_from_corners(_square_corners(_CENTER, _SIDE, angle, start_corner=start))
            assert abs(flipped - base) < 1e-6, f"angle={angle} start={start}: {flipped} != {base}"


def test_canonical_value():
    """规范角 = 真实转角折到 [-45, 45)：30°→30、100°→10、-50°→40。"""
    cases = [(30.0, 30.0), (100.0, 10.0), (-50.0, 40.0), (170.0, -10.0)]
    for actual, expected in cases:
        angle = canonical_angle_from_corners(_square_corners(_CENTER, _SIDE, actual))
        assert abs(angle - expected) < 1e-6, f"actual={actual}: {angle} != {expected}"


def test_output_range():
    """任意转角、任意角点起点：输出恒在 [-45, 45)。"""
    for actual in range(0, 360, 7):
        for start in range(4):
            angle = canonical_angle_from_corners(_square_corners(_CENTER, _SIDE, float(actual), start_corner=start))
            assert -45.0 <= angle < 45.0, f"actual={actual} start={start}: {angle} 越界"


def test_noise_robust():
    """角点 ±0.5 单位噪声下：输出贴近真值且 w/h 翻转差远小于 90° 跳变。"""
    rng = np.random.default_rng(42)
    for actual in (10.0, 38.0):
        diffs = []
        for _ in range(20):
            jitter = rng.uniform(-0.5, 0.5, size=(4, 2))
            corners0 = [tuple(p) for p in np.array(_square_corners(_CENTER, _SIDE, actual)) + jitter]
            corners1 = corners0[1:] + corners0[:1]  # 同一组含噪角点平移起点
            a0 = canonical_angle_from_corners(corners0)
            a1 = canonical_angle_from_corners(corners1)
            assert abs(a0 - actual) < 1.0
            diffs.append(abs(a1 - a0))
        assert max(diffs) < 1.0, f"actual={actual}: 翻转差 {max(diffs)}°"
