"""仿真世界高阶操作测试（issue #503）：隐形围栏物理、扶正、对象 yaw 步进、拖拽钳制纯函数。

直接驱动 SimWorld / 物理引擎（无网络）：方块/托盘板被推向工作台边缘被隐形围栏拦下
不出界；翻转方块扶正后直立（彩色面朝上）且 XY 不变、持有中扶正被拒；方块/托盘整板/
任务卡绕世界 Z 步进旋转（±5°/±45°）后姿态正确；拖拽钳制纯函数界内不动/界外钳到边。
"""

from __future__ import annotations

import math

import pytest

from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion
from simulator.world.entities import BlockColor
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world
from simulator.world.world import PLATE_BODY, TABLE_HALF_EXTENT, TABLE_SURFACE_Z, clamp_point_to_fence

# 抓取时法兰高度：台面 z=0 + 方块边长 0.03 = 方块顶面；flange_z=0.07 时压缩量 0.02 ≥ 密封量
GRIP_Z = 0.07


def _down_pose(x: float, y: float, z: float, yaw: float = 0.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(math.pi, 0.0, yaw)
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


def _descend_to(world, x: float, y: float, z: float) -> None:
    """真实机器人抓放下压流程：先平移到 (x,y) 悬停再垂直下降到 z（与 test_world_model 同口径）。"""
    world.move_flange(_down_pose(x, y, 0.2))
    world.move_flange(_down_pose(x, y, z))


def _grip_block(world, block) -> None:
    """把法兰移到方块正上方并吸取（前置成功断言）。"""
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    assert world.grip() is block


def _tip_block_side(world, block) -> None:
    """把方块在台面放倒（绕 X 转 90° 侧躺）并沉降（立方体侧躺中心高 = 半边长）。"""
    pose = world.block_pose(block)
    half = block.edge / 2.0
    q = rpy_to_quaternion(math.pi / 2, 0.0, 0.0)
    world.physics.set_pose(
        world.block_body(block),
        RobotPose(x=pose.x, y=pose.y, z=half, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
    )
    world.step(2000)


# ---------- 隐形围栏（issue #503：工作台边缘恒启用物理边界） ----------


def test_fence_keeps_block_inside_when_pushed() -> None:
    """方块被推向工作台边缘：隐形围栏把它拦在围栏内（不出界、不弹飞）。

    无围栏时方块在无限台面上滑出工作台；有围栏后方块中心始终 ≤ 围栏半边长 − 半方块。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    world.set_block_pose(block, 0.55, 0.0, 0.0)
    world.physics.set_velocity(world.block_body(block), linear=(2.0, 0.0, 0.0))
    world.step(3000)
    limit = TABLE_HALF_EXTENT - block.edge / 2.0
    assert block.x <= limit + 2e-3, f"方块越出 +X 围栏: {block.x:.4f} > {limit:.4f}"
    assert block.x >= -limit - 2e-3, f"方块越出 -X 围栏: {block.x:.4f}"
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)  # 未掉出/未弹高


def test_fence_keeps_plate_inside_when_pushed() -> None:
    """托盘板被推向工作台边缘同样被隐形围栏拦下（板中心 ≤ 围栏半边长 − 板半宽）。"""
    world = default_world(seed=1)
    world.tray.x, world.tray.y = 0.4, 0.0
    world.sync_entities_to_engine()
    world.physics.set_velocity(PLATE_BODY, linear=(2.0, 0.0, 0.0))
    world.step(3000)
    pose = world.physics.get_pose(PLATE_BODY)
    lx, _ly = world.base_to_table(pose.x, pose.y)
    limit = TABLE_HALF_EXTENT - world.tray.plate.half_x
    assert lx <= limit + 2e-3, f"托盘板越出 +X 围栏: {lx:.4f} > {limit:.4f}"
    assert lx >= -limit - 2e-3, f"托盘板越出 -X 围栏: {lx:.4f}"


def test_fence_follows_workbench_rotation() -> None:
    """围栏随工作台 yaw 旋转：方块被推向旋转后围栏的 +X 局部墙，仍被拦在局部系围栏内。

    工作台旋转后重镜像（sync_entities_to_engine 内同步围栏位姿），"围栏内"按工作台
    局部系判定——方块中心局部坐标 ≤ 围栏半边长 − 半方块。
    """
    world = default_world(seed=1)
    world.workbench.yaw = math.pi / 4
    world.workbench.x = -0.4
    world.workbench.y = 0.1
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    world.set_block_pose(block, 0.55, 0.0, 0.0)
    world.sync_entities_to_engine()
    # 沿旋转后工作台局部 +X（基系 = 世界 yaw 旋转方向）给初速度
    c, s = math.cos(world.workbench.yaw), math.sin(world.workbench.yaw)
    world.physics.set_velocity(world.block_body(block), linear=(c * 2.0, s * 2.0, 0.0))
    world.step(3000)
    limit = TABLE_HALF_EXTENT - block.edge / 2.0
    assert block.x <= limit + 2e-3, f"旋转后围栏内方块越出局部 +X: {block.x:.4f}"
    assert block.y == pytest.approx(0.0, abs=0.05)  # 沿局部 +X 滑行，无横向漂移


# ---------- 扶正（issue #503：保持 XY，姿态写回直立） ----------


def test_right_block_makes_tipped_block_upright_keeping_xy() -> None:
    """侧躺方块扶正后直立（彩色面朝上），XY 与中心 z 不变。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    _tip_block_side(world, block)
    up = rotate_vector(world.block_pose(block).quaternion, (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.5, "前置：方块应已侧躺"
    xy_before = (block.x, block.y)
    z_before = world.block_pose(block).z
    world.right_block(block.color)
    pose2 = world.block_pose(block)
    up2 = rotate_vector(pose2.quaternion, (0.0, 0.0, 1.0))
    assert up2[2] > 0.99, "扶正后方块应直立（彩色面朝上）"
    assert block.x == pytest.approx(xy_before[0], abs=1e-3)
    assert block.y == pytest.approx(xy_before[1], abs=1e-3)
    assert pose2.z == pytest.approx(z_before, abs=1e-3)  # 中心 z 不变（30mm 立方体翻倒/直立同高）
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)  # 底高回到台面


def test_right_block_rejected_while_holding() -> None:
    """持有中被吸盘吸住的方法块扶正被拒（明确错误，世界状态不变）。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    with pytest.raises(SimulatorError, match="持有"):
        world.right_block(block.color)
    assert world.toolhead.holding is block
    assert block.state.value == "gripped"


def test_right_all_blocks_upright_all() -> None:
    world = default_world(seed=1)
    for block in world.blocks:
        _tip_block_side(world, block)
    world.right_all_blocks()
    for block in world.blocks:
        up = rotate_vector(world.block_pose(block).quaternion, (0.0, 0.0, 1.0))
        assert up[2] > 0.99, f"{block.color} 未直立"
        assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)


def test_right_all_blocks_rejected_while_holding() -> None:
    world = default_world(seed=1)
    _grip_block(world, world.blocks[0])
    with pytest.raises(SimulatorError, match="持有"):
        world.right_all_blocks()


# ---------- 对象 yaw 步进（issue #503：绕世界 Z 轴，±5°/±45°） ----------


def test_rotate_yaw_block_steps_5_and_45() -> None:
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    before = block.yaw
    world.rotate_yaw("block:red", 5)
    assert block.yaw == pytest.approx(before + math.radians(5), abs=1e-3)
    world.rotate_yaw("block:red", 45)
    assert block.yaw == pytest.approx(before + math.radians(50), abs=1e-3)
    world.rotate_yaw("block:red", -5)
    assert block.yaw == pytest.approx(before + math.radians(45), abs=1e-3)


def test_rotate_yaw_tray_rotates_plate_blocks_not_flung() -> None:
    """托盘整板刚性旋转：板 yaw 步进正确；板上已放置的方块不随动（摩擦拖拽下仍
    留在台面/板面，未被抛飞、不出界）。"""
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    sx, sy = world.tray.slot_center(BlockColor.BLUE)
    world.set_block_pose(block, sx, sy, 0.0)
    world.step(500)
    before = world.tray.yaw
    world.rotate_yaw("tray", 45)
    assert world.tray.yaw == pytest.approx(before + math.radians(45), abs=1e-6)
    world.rotate_yaw("tray", -5)
    assert world.tray.yaw == pytest.approx(before + math.radians(40), abs=1e-6)
    # 板上方块未被抛飞：z 停在板面或台面（未被顶起/穿透）
    assert block.z >= -1e-3
    assert block.z <= world.tray.plate.thickness + block.edge / 2.0 + 1e-3
    assert abs(block.x) <= TABLE_HALF_EXTENT and abs(block.y) <= TABLE_HALF_EXTENT


def test_rotate_yaw_card_updates_yaw() -> None:
    """任务卡（非物理实体）yaw 步进：yaw 字段变化，面板视图基系朝向随之变化。"""
    world = default_world(seed=1)
    card = world.task_cards[0]
    before = card.yaw
    world.rotate_yaw("card:1", -45)
    assert card.yaw == pytest.approx(before + math.radians(-45), abs=1e-9)
    view = world.panel_view()
    item = next(c for c in view["task_cards"] if c["slot_index"] == 1)
    assert item["base_yaw"] == pytest.approx(world.table_yaw_to_base(card.yaw), abs=1e-9)


def test_rotate_yaw_bad_delta_rejected() -> None:
    world = default_world(seed=1)
    with pytest.raises(ValueError, match="档位"):
        world.rotate_yaw("block:red", 10)
    with pytest.raises(ValueError, match="档位"):
        world.rotate_yaw("tray", -90)


def test_rotate_yaw_unknown_target_rejected() -> None:
    world = default_world(seed=1)
    with pytest.raises(ValueError):
        world.rotate_yaw("block:cyan", 5)
    with pytest.raises(ValueError):
        world.rotate_yaw("car:1", 5)
    with pytest.raises(SimulatorError):
        world.rotate_yaw("card:9", 5)


def test_rotate_yaw_block_rejected_while_holding() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    with pytest.raises(SimulatorError, match="持有"):
        world.rotate_yaw("block:red", 5)


# ---------- 拖拽钳制纯函数（issue #503：界内不动、界外钳到边） ----------


def test_clamp_point_to_fence_keeps_inside_unchanged() -> None:
    assert clamp_point_to_fence(0.1, -0.1, 0.015, 0.015) == (0.1, -0.1)
    assert clamp_point_to_fence(0.0, 0.0, 0.1485, 0.105) == (0.0, 0.0)
    assert clamp_point_to_fence(0.4, 0.4, 0.015, 0.015) == (0.4, 0.4)


def test_clamp_point_to_fence_clamps_outside_to_edge() -> None:
    limit = TABLE_HALF_EXTENT - 0.015
    assert clamp_point_to_fence(5.0, -5.0, 0.015, 0.015) == (limit, -limit)
    assert clamp_point_to_fence(-5.0, 5.0, 0.015, 0.015) == (-limit, limit)
    # 只钳出界的轴
    assert clamp_point_to_fence(5.0, 0.1, 0.015, 0.015) == (limit, 0.1)
    assert clamp_point_to_fence(0.1, -5.0, 0.015, 0.015) == (0.1, -limit)
