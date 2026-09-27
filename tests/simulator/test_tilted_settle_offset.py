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
from sim_world_testkit import GRIP_Z, _descend_to

from robot_protocol.pose import (
    RobotPose,
    quaternion_multiply,
    quaternion_to_rotation_matrix,
    rpy_to_quaternion,
)
from simulator.config.mount import ToolheadMount
from simulator.world.entities import BlockColor
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, default_world
from simulator.world.spring import SUCTION_REST_LENGTH
from simulator.world.world import SimWorld

# 立方块高（显式覆盖 0.03 保持立方体宽=高几何——默认块高已改实测 16mm 非立方，
# 本测试锁倾斜沉降机理需立方几何）；台面空位（避默认块簇/托盘/台缘）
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


# ─── 抓取建模级：块顶面贴合歪杯面（SimWorld._align_block_to_cup_face） ───


def _block_tilt_deg(world: SimWorld, block) -> float:
    """引擎原始四元数下块顶面法向（局部 +Z）与世界竖直的夹角（度）。"""
    pose = world.physics.get_pose(world.block_body(block))
    rotation = quaternion_to_rotation_matrix(pose.qw, pose.qx, pose.qy, pose.qz)
    return math.degrees(math.acos(max(-1.0, min(1.0, rotation[2][2]))))


def test_grip_with_tilted_cup_aligns_block_to_cup_face() -> None:
    """2.4° 歪杯吸附 → 块被吸着也歪 ≈2.4°；直杯（tilt=0）吸附 → 块保持平。"""
    world = default_world(mount=ToolheadMount(suction_tilt_sx=math.radians(2.4)))
    block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    assert world.grip() is block
    assert _block_tilt_deg(world, block) == pytest.approx(2.4, abs=0.3), "块未随杯面倾斜（底噪保真被破坏）"

    world_straight = default_world(mount=ToolheadMount(suction_tilt_sx=0.0))
    block2 = next(b for b in world_straight.blocks if b.color is BlockColor.BLUE)
    bx2, by2 = world_straight.table_to_base(block2.x, block2.y)
    _descend_to(world_straight, bx2, by2, GRIP_Z)
    assert world_straight.grip() is block2
    assert _block_tilt_deg(world_straight, block2) <= 0.1, "直杯吸附不应引入倾斜"


def test_tilted_grip_carry_settles_half_height_shift() -> None:
    """全链条（#1939）：歪杯吸附 → 携带（不旋腕，隔离锥摆）→ 干净位释放 →
    沉降位移 ≈ 块半高×sin(2.4°)（默认块高 16mm 口径 ≈ 0.33mm——机理锁；
    30mm 立方时代曾对应实机公共底噪 0.65mm，16mm 实测块高下底噪归因待重测）。"""
    world = default_world(mount=ToolheadMount(suction_tilt_sx=math.radians(2.4)))
    block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    assert world.grip() is block
    # 业务包络内的两种放置高度：贴放（任务放置 z 语义：块顶 0.016 + 静止长 0.06）
    # 与自检舞步压深 4mm（SELF_CHECK_PRESS_M）。「沿杆推」假动作 = 压深×sinτ
    # （20mm 深压 → 0.83mm，实机被密封唇剪切顺从吸收、从未观测；业务最深
    # 4mm → ≈0.12mm）——释放须落在 (h/2)sinτ 邻域，超出即「泵关脱附失效」
    # （解焊后法兰抬离压缩量+余量，杯唇离面，块只受重力沉降）。
    # 每轮换新目标位独立测量（相对本轮目标）：沉降定向同侧且重吸不回中（焊接保持
    # 相对偏移），固定目标下第二轮起为累计值 ≈ 2×单轮，会跨轮叠加稀释断言
    rounds = (
        ((-0.10, 0.10), DEFAULT_BLOCK_HEIGHT + SUCTION_REST_LENGTH),
        ((-0.05, 0.10), DEFAULT_BLOCK_HEIGHT + SUCTION_REST_LENGTH - 0.004),
    )
    for (target_x, target_y), place_z in rounds:
        tx, ty = world.table_to_base(target_x, target_y)
        _descend_to(world, tx, ty, place_z)
        assert world.release() is not None
        world.step(3000)
        shift = math.hypot(block.x - target_x, block.y - target_y) * 1000
        expected = (DEFAULT_BLOCK_HEIGHT / 2) * math.sin(math.radians(2.4)) * 1000
        # 下限区分「真沉降」与引擎噪声（~0.03mm）；压深轮 0.27mm 贴近 0.2 下限属正常
        assert _TOL_MM * 4 <= shift <= expected + 0.35, (
            f"放置法兰 z={place_z:.3f} 沉降位移 {shift:.2f}mm 偏离机理预测 {expected:.2f}mm"
            "（沿杆推假动作回归——泵关脱附失效）"
        )
        # 在本轮目标位上重新吸附做第二档高度
        _descend_to(world, tx, ty, GRIP_Z)
        assert world.grip() is block
