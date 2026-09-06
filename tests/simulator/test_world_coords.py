# SPDX-License-Identifier: Apache-2.0
"""simulator/world/coords.py 纯坐标变换单测（issue #869，L0 层）。

直接锁 simulator.world.coords 纯函数：正变换/逆变换回代（x/y 与 yaw 各一组）、
直立四元数 = Rz(wyaw)、xy_within_square 边界（含吸附判定式语义：半边长减投影圆
半径）。按 tests/AGENTS.md「同一生产数学只锁一层」：锁纯函数层即可，不重复经
SimWorld 方法锁同一数学（方法层行为由 test_world_model / test_world_ops 既有断言
守护）。断言用闭式解（平移/90° 旋转/特殊角）与 robot_protocol 公共实现
（quaternion_to_rotation_matrix）作独立 oracle，不复刻生产公式。
"""

from __future__ import annotations

import math

import pytest

from robot_protocol.pose import quaternion_to_rotation_matrix
from simulator.world import coords
from simulator.world.entities import BLOCK_EDGE_BY_COLOR, BlockColor
from simulator.world.spring import SUCTION_TIP_RADIUS

# 方块 30mm（默认六块边长单一数据源 BLOCK_EDGE_BY_COLOR，#1421）
BLOCK_EDGE = BLOCK_EDGE_BY_COLOR[BlockColor.RED]

# ---------- table_to_base / base_to_table 正变换/逆变换（x/y 一组） ----------


def test_table_to_base_zero_yaw_is_pure_translation() -> None:
    """wyaw=0 时局部系 → 基系 = 纯平移（闭式解）。"""
    wx, wy, wyaw = 0.3, -0.2, 0.0
    assert coords.table_to_base(wx, wy, wyaw, 0.1, 0.2) == pytest.approx((0.4, 0.0), abs=1e-12)
    assert coords.table_to_base(wx, wy, wyaw, -0.1, 0.05) == pytest.approx((0.2, -0.15), abs=1e-12)


def test_table_to_base_quarter_turn_is_rotation() -> None:
    """wyaw=π/2 时局部系 +X 轴 → 基系 +Y 轴（闭式解，yaw 逆时针为正）。"""
    wx, wy, wyaw = 0.0, 0.0, math.pi / 2
    assert coords.table_to_base(wx, wy, wyaw, 0.1, 0.0) == pytest.approx((0.0, 0.1), abs=1e-12)
    assert coords.table_to_base(wx, wy, wyaw, 0.0, 0.1) == pytest.approx((-0.1, 0.0), abs=1e-12)


def test_base_to_table_inverts_table_to_base() -> None:
    """逆变换回代：任意工作台位姿下 base_to_table ∘ table_to_base = 恒等（x/y 一组）。"""
    wx, wy, wyaw = 0.3, -0.2, 0.7
    for x, y in ((0.1, 0.2), (-0.3, 0.15), (0.0, 0.0)):
        bx, by = coords.table_to_base(wx, wy, wyaw, x, y)
        rx, ry = coords.base_to_table(wx, wy, wyaw, bx, by)
        assert (rx, ry) == pytest.approx((x, y), abs=1e-12)


def test_table_to_base_inverts_base_to_table() -> None:
    """正变换回代：table_to_base ∘ base_to_table = 恒等（x/y 一组）。"""
    wx, wy, wyaw = -0.1, 0.4, -1.2
    for bx, by in ((0.2, 0.3), (-0.5, 0.1), (0.0, 0.0)):
        lx, ly = coords.base_to_table(wx, wy, wyaw, bx, by)
        rx, ry = coords.table_to_base(wx, wy, wyaw, lx, ly)
        assert (rx, ry) == pytest.approx((bx, by), abs=1e-12)


# ---------- table_yaw_to_base / base_yaw_to_table（yaw 一组） ----------


def test_yaw_round_trip() -> None:
    """yaw 变换回代：base_yaw_to_table ∘ table_yaw_to_base = 恒等（yaw 一组）。"""
    wyaw, yaw = 0.6, -1.1
    assert coords.base_yaw_to_table(wyaw, coords.table_yaw_to_base(wyaw, yaw)) == pytest.approx(yaw, abs=1e-12)
    assert coords.table_yaw_to_base(wyaw, coords.base_yaw_to_table(wyaw, yaw)) == pytest.approx(yaw, abs=1e-12)


def test_yaw_transform_closed_form() -> None:
    """yaw 变换闭式解：基系朝向 = 局部朝向 + 工作台 yaw（纯加法）。"""
    wyaw, yaw = 0.5, 0.2
    assert coords.table_yaw_to_base(wyaw, yaw) == pytest.approx(0.7, abs=1e-12)
    assert coords.base_yaw_to_table(wyaw, 0.7) == pytest.approx(0.2, abs=1e-12)


# ---------- table_upright_quaternion = Rz(wyaw) ----------


def test_table_upright_quaternion_is_rz() -> None:
    """直立四元数 = Rz(wyaw)：旋转矩阵与绕 Z 旋转 wyaw 的闭式矩阵一致（独立 oracle）。"""
    wyaw = 0.9
    qw, qx, qy, qz = coords.table_upright_quaternion(wyaw)
    rot = quaternion_to_rotation_matrix(qw, qx, qy, qz)
    c, s = math.cos(wyaw), math.sin(wyaw)
    expected = ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))
    for i in range(3):
        for j in range(3):
            assert rot[i, j] == pytest.approx(expected[i][j], abs=1e-12)


def test_table_upright_quaternion_special_angles() -> None:
    """直立四元数特殊角闭式解：wyaw=0 → 单位四元数；wyaw=π/2 → (√2/2,0,0,√2/2)。"""
    assert coords.table_upright_quaternion(0.0) == pytest.approx((1.0, 0.0, 0.0, 0.0), abs=1e-12)
    assert coords.table_upright_quaternion(math.pi / 2) == pytest.approx(
        (math.sqrt(2) / 2, 0.0, 0.0, math.sqrt(2) / 2), abs=1e-12
    )


# ---------- xy_within_square 边界 ----------


def test_xy_within_square_axis_aligned_bounds() -> None:
    """yaw=0（c=1,s=0）：轴对齐正方形边界——边界含入（<=）、越界出。"""
    half = 0.1
    assert coords.xy_within_square(1.0, 0.0, half, 0.0, half)  # +X 边
    assert coords.xy_within_square(1.0, 0.0, 0.0, half, half)  # +Y 边
    assert coords.xy_within_square(1.0, 0.0, half, half, half)  # 角点（<= 含入）
    assert coords.xy_within_square(1.0, 0.0, -half, -half, half)
    assert coords.xy_within_square(1.0, 0.0, 0.0, 0.0, half)  # 原点
    assert not coords.xy_within_square(1.0, 0.0, half + 1e-9, 0.0, half)  # 越 +X 边
    assert not coords.xy_within_square(1.0, 0.0, 0.0, half + 1e-9, half)  # 越 +Y 边
    assert not coords.xy_within_square(1.0, 0.0, half + 1e-9, half + 1e-9, half)  # 越角点


def test_xy_within_square_quarter_turn_is_axis_swap() -> None:
    """yaw=π/2（c=0,s=1）：旋转后局部坐标 = 基系偏移坐标轴互换（闭式解，独立 oracle）。

    判定式 = 旋转后各分量幅值 ≤ half；90° 旋转下 x'=dy、y'=-dx，直接闭式对照。
    """
    half = 0.1
    assert coords.xy_within_square(0.0, 1.0, 0.0, 0.09, half)  # x'=dy=0.09 ≤ half
    assert coords.xy_within_square(0.0, 1.0, 0.09, 0.0, half)  # y'=-dx=-0.09 ≤ half
    assert coords.xy_within_square(0.0, 1.0, 0.09, 0.09, half)  # 角点
    assert not coords.xy_within_square(0.0, 1.0, 0.0, 0.11, half)  # x'=0.11 > half
    assert not coords.xy_within_square(0.0, 1.0, 0.11, 0.0, half)  # |y'|=0.11 > half


def test_xy_within_square_suction_geometry() -> None:
    """吸附判定式语义：半边长减投影圆半径（方块顶面内缩 SUCTION_TIP_RADIUS，issue #508）。

    吸附判定把吸嘴尖投影圆（半径 SUCTION_TIP_RADIUS）完全落入方块顶面判定为有效，
    故传给 xy_within_square 的 half = 方块半边长 − 投影圆半径。本用例锁该传参语义
    与边界行为（尺寸单一数据源 = 实体/弹簧常量，不硬编码数字）。
    """
    half = BLOCK_EDGE / 2.0 - SUCTION_TIP_RADIUS  # 方块 30mm、吸盘唇边半径 4.5mm
    assert half > 0.0
    # 吸嘴尖偏移恰好 = half（投影圆贴顶面边缘）：含入
    assert coords.xy_within_square(1.0, 0.0, half, 0.0, half)
    assert coords.xy_within_square(1.0, 0.0, 0.0, half, half)
    # 再向外 1e-9：投影圆越出顶面，判定出界（吸附不成立）
    assert not coords.xy_within_square(1.0, 0.0, half + 1e-9, 0.0, half)
    # 吸嘴尖位于方块顶面中心：显然含入
    assert coords.xy_within_square(1.0, 0.0, 0.0, 0.0, half)
