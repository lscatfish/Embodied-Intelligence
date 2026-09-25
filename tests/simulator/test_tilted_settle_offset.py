# SPDX-License-Identifier: Apache-2.0
"""倾斜块单边先触的沉降位移物理回归（#1939 底噪机理，2026-09-25 实机闭环）。

实机两轮（自检开/关）六步入槽残差公共分量恒为 (+0.65,+0.67)mm X 向——与
吸盘倾角 2.4°（suction.tilt_sx，#1937 效应标定）经本机理换算的
块半高 15mm × sin(2.4°) ≈ 0.63mm 分毫不差：块被歪吸盘吸着也是歪的，松手
单边先触、绕接触棱压平，中心平移 (h/2)·sinθ；放置腕角族近恒定 → 方向恒定。

本测试锁「倾斜角 → 沉降位移」物理传递（纯物理无渲染）：
- θ=0 → 位移 0（对照）；
- 位移幅值 ≈ (h/2)·sinθ（容差 0.05mm，θ∈{1°, 2.4°}）；
- 位移方向 = 倾斜低边方向 φ（旋转跟随，容差 0.05mm）。

改动摩擦/材质/接触求解若使此传递漂移，实机放置底噪模型随之失真——红即信号。
"""

from __future__ import annotations

import math

import pytest

from robot_protocol.pose import RobotPose, quaternion_multiply, rpy_to_quaternion
from simulator.world.layout import default_world
from simulator.world.world import SimWorld

# 立方块高（#1816 默认等高 30mm）；台面空位（避默认块簇/托盘/台缘）
_BLOCK_HEIGHT_M = 0.03
_TABLE_LOCAL_XY = (0.1, -0.4)
_TOL_MM = 0.05


def _tilted_settle_shift(world: SimWorld, block, theta_deg: float, phi_deg: float) -> tuple[float, float]:
    """把块摆成倾斜 θ（低边方向 φ）单边先触台面，沉降后返回 XY 位移（mm）。"""
    theta, phi = math.radians(theta_deg), math.radians(phi_deg)
    # q = Rz(φ)·Rx(θ)：先绕 X 倾斜，再旋到指定低边方向
    tilt = rpy_to_quaternion(theta, 0.0, 0.0)
    yaw = rpy_to_quaternion(0.0, 0.0, phi)
    qw, qx, qy, qz = quaternion_multiply(yaw, tilt)
    # 倾斜后最低棱到中心的竖直距离 = (h/2)cosθ + (w/2)sinθ（立方体宽=高）
    z = (_BLOCK_HEIGHT_M / 2) * (math.cos(theta) + math.sin(theta)) - 1e-5
    target_x, target_y = world.table_to_base(*_TABLE_LOCAL_XY)
    world.physics.set_pose(
        world.block_body(block),
        RobotPose(x=target_x, y=target_y, z=z, qw=qw, qx=qx, qy=qy, qz=qz),
    )
    world.step(3000)
    pose = world.block_pose(block)
    return ((pose.x - target_x) * 1000, (pose.y - target_y) * 1000)


@pytest.fixture
def settle_world():
    world = default_world()
    world.apply_block_heights({block.color: _BLOCK_HEIGHT_M for block in world.blocks})
    return world


@pytest.mark.parametrize("theta_deg,phi_deg", [(1.0, 0.0), (2.4, 90.0), (2.4, 270.0)])
def test_tilted_settle_shift_matches_half_height_sine(settle_world, theta_deg, phi_deg) -> None:
    """位移幅值 ≈ (h/2)·sinθ 且方向随 φ 旋转（实机底噪 2.4°→0.65mm 的机理锁）。"""
    block = settle_world.blocks[0]
    dx, dy = _tilted_settle_shift(settle_world, block, theta_deg, phi_deg)
    expected = (_BLOCK_HEIGHT_M / 2) * math.sin(math.radians(theta_deg)) * 1000
    assert math.hypot(dx, dy) == pytest.approx(expected, abs=_TOL_MM), (
        f"θ={theta_deg}° 沉降位移 {math.hypot(dx, dy):.2f}mm ≠ 预测 {expected:.2f}mm"
    )
    # 方向：低边在 +Y（φ=0）→ 压平后中心向 +Y 挪；φ=90° → −X；φ=270° → +X
    expected_xy = {
        0.0: (0.0, expected),
        90.0: (-expected, 0.0),
        270.0: (expected, 0.0),
    }[phi_deg]
    assert (dx, dy) == pytest.approx(expected_xy, abs=_TOL_MM), f"位移方向不随 φ：({dx:+.2f},{dy:+.2f})"


def test_flat_settle_no_shift(settle_world) -> None:
    """θ=0 对照：平放沉降位移为 0（排除台面倾斜/漂移混淆）。"""
    block = settle_world.blocks[0]
    dx, dy = _tilted_settle_shift(settle_world, block, 0.0, 0.0)
    assert math.hypot(dx, dy) <= _TOL_MM, f"平放沉降位移 {math.hypot(dx, dy):.2f}mm ≠ 0"
