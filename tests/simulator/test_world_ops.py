# SPDX-License-Identifier: Apache-2.0
"""仿真世界高阶操作测试（issue #503 + #549 + #1092）：隐形围栏物理、扶正、对象 yaw 步进、拖拽钳制纯函数。

直接驱动 SimWorld / 物理引擎（无网络）：方块/托盘板被推向工作台边缘被隐形围栏拦下
不出界；翻转方块扶正后直立（彩色面朝上）且 XY 不变、持有中扶正被拒；方块/托盘整板/
任务卡绕世界 Z 步进旋转（±5°/±45°）后姿态正确——托盘整板旋转/移动时板上接触方块
钢体随动（issue #549：含翻倒方块保持翻倒姿态、纯平移用例）；拖拽钳制纯函数界内
不动/界外钳到边；拖拽写入零穿透（issue #1092：钳制落点贴墙不被弹开、落高按
footprint 判定不嵌板体）。
"""

from __future__ import annotations

import math

import pytest
from sim_world_testkit import _grip_block, _tip_block_side

from robot_protocol.pose import (
    RobotPose,
    quaternion_multiply,
    rotate_vector,
    rpy_to_quaternion,
)
from simulator.world.entities import BlockColor, BlockState
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world
from simulator.world.world import PLATE_BODY, TABLE_HALF_EXTENT, TABLE_SURFACE_Z, clamp_point_to_fence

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
    """侧躺方块扶正后直立（彩色面朝上），XY 与**底高**不变（#1422：高度≠边长时
    翻倒/直立中心高不同——翻倒侧躺中心 z = 半边长，直立中心 z = 底高 + 半高；
    保持底面贴接触面是正确语义，既有「中心 z 不变」只对立方体成立）。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    _tip_block_side(world, block)
    up = rotate_vector(world.block_pose(block).quaternion, (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.5, "前置：方块应已侧躺"
    xy_before = (block.x, block.y)
    z_bottom_before = block.z  # 底面接触高度（侧躺仍贴台面 0）
    world.right_block(block.color)
    pose2 = world.block_pose(block)
    up2 = rotate_vector(pose2.quaternion, (0.0, 0.0, 1.0))
    assert up2[2] > 0.99, "扶正后方块应直立（彩色面朝上）"
    assert block.x == pytest.approx(xy_before[0], abs=1e-3)
    assert block.y == pytest.approx(xy_before[1], abs=1e-3)
    assert block.z == pytest.approx(z_bottom_before, abs=1e-3)  # 底高保持（回贴接触面）
    assert pose2.z == pytest.approx(block.z + block.height / 2.0, abs=1e-3)  # 直立质心 = 底高 + 半高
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


def test_rotate_yaw_tray_blocks_follow_rigidly() -> None:
    """托盘整板刚性旋转：板上接触方块钢体随动（摩擦力简化等效，issue #549）。

    骑板方块（落槽 + 板面非槽位）相对托盘中心的向量随 Δyaw 同量转动、方块 yaw
    同步增加、底面仍贴板面、落槽状态随板保持；台面上的方块位姿不受影响。
    """
    world = default_world(seed=1)
    # 落槽方块（BLUE 槽）+ 板面非槽位置方块（GREEN）
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    green = next(b for b in world.blocks if b.color is BlockColor.GREEN)
    bx, by = world.tray.slot_center(BlockColor.BLUE)
    world.set_block_pose(blue, bx, by, 0.0)
    world.set_block_pose(green, 0.22, 0.04, 0.1)
    world.step(500)
    # 台面方块（RED 保持默认位置）
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    red_before = world.block_pose(red)
    # 前置：骑板方块底面贴板面（引擎沉降有 ~1e-5 级接触噪声，容差取 1e-3，仍 ≪ 台面 6mm）
    assert blue.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)
    assert green.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)

    before = world.tray.yaw
    world.rotate_yaw("tray", 45)
    assert world.tray.yaw == pytest.approx(before + math.radians(45), abs=1e-6)

    delta = math.radians(45)
    c, s = math.cos(delta), math.sin(delta)
    for block, old_local, old_yaw in ((blue, (bx, by), 0.0), (green, (0.22, 0.04), 0.1)):
        # 相对托盘旧中心的向量绕 Δyaw 旋转后叠加到新托盘中心（旋转不改托盘 x/y）
        dx, dy = old_local[0] - world.tray.x, old_local[1] - world.tray.y
        expected_x = world.tray.x + c * dx - s * dy
        expected_y = world.tray.y + s * dx + c * dy
        assert block.x == pytest.approx(expected_x, abs=1e-3)
        assert block.y == pytest.approx(expected_y, abs=1e-3)
        assert block.yaw == pytest.approx(old_yaw + delta, abs=1e-3)  # yaw 同步增加
        assert block.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)  # 仍贴板面
    # 落槽方块随板旋转后仍在对应槽内、板面非槽位方块仍 ON_TABLE（刚体随动 state 保持）
    assert blue.state is BlockState.IN_SLOT
    assert green.state is BlockState.ON_TABLE
    # 台面方块位姿不受影响
    red_after = world.block_pose(red)
    assert red_after.x == pytest.approx(red_before.x, abs=1e-3)
    assert red_after.y == pytest.approx(red_before.y, abs=1e-3)
    assert red_after.rz == pytest.approx(red_before.rz, abs=1e-3)


def test_rotate_yaw_tray_tipped_block_stays_tipped() -> None:
    """托盘整板旋转：翻倒方块保持翻倒姿态（禁止扶正），中心绕托盘中心转动、底面贴板面。

    姿态四元数 = Rz(45°)⊗原四元数（quaternion_multiply 验算，robot_protocol 公共实现）。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.GREEN)
    old_local = (0.22, 0.04)
    world.set_block_pose(block, old_local[0], old_local[1], 0.0)
    world.step(200)
    # 直接经引擎把方块在板面摆成躺倒姿态（绕 X 90°，底面贴板面，中心高 = thickness + 半边长）
    q_tip = rpy_to_quaternion(math.pi / 2, 0.0, 0.0)
    pose = world.block_pose(block)
    world.physics.set_pose(
        world.block_body(block),
        RobotPose(
            x=pose.x,
            y=pose.y,
            z=world.tray.plate.thickness + block.edge / 2.0,
            qw=q_tip[0],
            qx=q_tip[1],
            qy=q_tip[2],
            qz=q_tip[3],
        ),
    )
    world.refresh_block(block)
    assert block.z == pytest.approx(world.tray.plate.thickness, abs=1e-6)  # 底面贴板面
    before = world.block_pose(block)

    world.rotate_yaw("tray", 45)

    delta = math.radians(45)
    c, s = math.cos(delta), math.sin(delta)
    dx, dy = old_local[0] - world.tray.x, old_local[1] - world.tray.y
    expected_x, expected_y = world.table_to_base(world.tray.x + c * dx - s * dy, world.tray.y + s * dx + c * dy)
    after = world.block_pose(block)
    # 中心绕托盘中心转动
    assert after.x == pytest.approx(expected_x, abs=1e-3)
    assert after.y == pytest.approx(expected_y, abs=1e-3)
    # 姿态 = Rz(45°)⊗原四元数（quaternion_multiply 验算）
    rz_q = rpy_to_quaternion(0.0, 0.0, delta)
    expected_q = quaternion_multiply(rz_q, before.quaternion)
    assert (after.qw, after.qx, after.qy, after.qz) == pytest.approx(expected_q, abs=1e-3)
    # 底面仍贴板面、仍为躺倒姿态（禁止扶正）
    assert block.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)
    up = rotate_vector(after.quaternion, (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.5, "翻倒方块不应被扶正"


def test_set_tray_pose_translates_riders_rigidly() -> None:
    """set_tray_pose 平移：骑板方块随托盘同向量平移、yaw 不变、z 仍贴板面、落槽状态重判正确。

    刚体随动下骑板方块相对托盘中心的向量不变，落槽状态保持（槽块仍 IN_SLOT、板面
    非槽位方块仍 ON_TABLE），台面方块不动。
    """
    world = default_world(seed=1)
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    green = next(b for b in world.blocks if b.color is BlockColor.GREEN)
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.tray.slot_center(BlockColor.BLUE)
    world.set_block_pose(blue, bx, by, 0.0)
    world.set_block_pose(green, 0.22, 0.04, 0.1)
    world.step(500)
    blue_before = (blue.x, blue.y, blue.yaw)
    green_before = (green.x, green.y, green.yaw)
    red_before = (red.x, red.y, red.yaw)
    old_tray = (world.tray.x, world.tray.y, world.tray.yaw)
    assert blue.state is BlockState.IN_SLOT
    assert green.state is BlockState.ON_TABLE

    # 平移托盘（纯平移，Δyaw=0）：骑板方块同向量平移
    new_x, new_y, new_yaw = 0.30, 0.10, 0.0
    world.set_tray_pose(new_x, new_y, new_yaw)

    assert (world.tray.x, world.tray.y, world.tray.yaw) == pytest.approx((new_x, new_y, new_yaw))
    dx, dy = new_x - old_tray[0], new_y - old_tray[1]
    # 骑板方块同向量平移、yaw 不变、z 仍贴板面
    assert blue.x == pytest.approx(blue_before[0] + dx, abs=1e-3)
    assert blue.y == pytest.approx(blue_before[1] + dy, abs=1e-3)
    assert blue.yaw == pytest.approx(blue_before[2], abs=1e-6)
    assert blue.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)
    assert green.x == pytest.approx(green_before[0] + dx, abs=1e-3)
    assert green.y == pytest.approx(green_before[1] + dy, abs=1e-3)
    assert green.yaw == pytest.approx(green_before[2], abs=1e-6)
    assert green.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)
    # state 重判正确：槽块随板平移仍落槽、板面非槽位方块仍 ON_TABLE
    assert blue.state is BlockState.IN_SLOT
    assert green.state is BlockState.ON_TABLE
    # 台面方块不动
    assert (red.x, red.y, red.yaw) == pytest.approx(red_before)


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
        world.rotate_yaw("block:magenta", 5)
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


# ---------- 拖拽写入零穿透（issue #1092：钳制落点不穿墙、落高不嵌板） ----------


def test_fence_clamped_edge_write_settles_in_place() -> None:
    """方块钳到围栏极限写入后不被弹开：墙内侧面贴 ±TABLE_HALF_EXTENT 渲染边界，
    footprint 外缘到边界即停、与墙体零穿透（此前墙中心压边界，对象外缘穿墙 5mm
    被软接触弹开 ~13mm，裁判落点与沉降后位置不一致）。"""
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    x, y = clamp_point_to_fence(5.0, 0.0, block.edge / 2.0, block.edge / 2.0)
    world.set_block_pose(block, x, y, 0.0)
    world.step(100)
    assert block.x == pytest.approx(x, abs=2e-3), f"围栏极限落点被弹开: {block.x:.4f} ≠ {x:.4f}"
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)


def test_set_block_pose_rest_z_by_footprint_over_plate_edge() -> None:
    """方块落高按整块 footprint 与板矩形相交判定：中心在板外但 footprint 压板边
    → 板面厚度；完全在板外 → 台面 0（此前点判定把压边方块写 z=0，与板体穿透
    6mm，沉降弹开 ~25mm）。"""
    world = default_world(seed=1)
    plate = world.tray.plate
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    edge = world.tray.x + plate.half_x  # 板 +X 边
    world.set_block_pose(block, edge + 0.0065, 0.0, 0.0)  # 中心板外 6.5mm、压板边 8.5mm
    assert block.z == pytest.approx(plate.thickness, abs=1e-9)
    world.set_block_pose(block, edge + 0.05, 0.0, 0.0)  # 完全在板外
    assert block.z == pytest.approx(0.0, abs=1e-9)
    world.set_block_pose(block, world.tray.x, world.tray.y, 0.0)  # 中心在板内（既有行为）
    assert block.z == pytest.approx(plate.thickness, abs=1e-9)


def test_set_block_pose_rest_z_block_riding_plate_corner() -> None:
    """方块骑压板角（四角全在板外、板角顶入 footprint）同样落板面高度：板角
    反向判定补全四角判定的漏网构型。"""
    world = default_world(seed=1)
    plate = world.tray.plate
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    corner_x = world.tray.x + plate.half_x
    corner_y = world.tray.y + plate.half_y
    yaw = math.radians(30.0)
    # 方块中心在板角外对角方向 (8mm, 12mm)、yaw 30°：方块四角全在板外、
    # 板角落在方块 footprint 内
    world.set_block_pose(block, corner_x + 0.008, corner_y + 0.012, yaw)
    assert block.z == pytest.approx(plate.thickness, abs=1e-9)


def test_set_block_pose_plate_edge_write_settles_without_pop() -> None:
    """压板边写入不再被穿透弹飞：底高写板面后沉降只剩自然翻落（重心在板外、
    绕板边翻到台面），横向漂移远小于穿透弹飞的 ~25mm。"""
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    edge = world.tray.x + world.tray.plate.half_x
    cx = edge + 0.0065
    world.set_block_pose(block, cx, 0.0, 0.0)
    world.step(300)
    assert abs(block.x - cx) < 0.015, f"压板边写入沉降弹飞: {block.x:.4f}（写入 {cx:.4f}）"
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=5e-3)  # 翻落到台面


# ---------- 拖拽翻倒方块保持翻倒（issue #1091：对齐 set_tray_pose 保持语义） ----------


def test_set_block_pose_tipped_block_stays_tipped() -> None:
    """裁判拖拽翻倒方块：位置可平移、姿态不被静默扶正（对齐 set_tray_pose/apply_layout
    的「翻倒保持」语义）。

    此前 set_block_pose 恒以直立四元数镜像引擎，拖拽翻倒方块被静默扶正、彩色贴纸面
    朝向由投影 rz 决定（半任意）——「翻倒缺陷场景」被无声销毁；修复后姿态保引擎值、
    只平移 XY，yaw 参数对翻倒块不生效（投影 rz 无意义，扶正是 right_block 显式职责）。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    world.set_block_pose(block, -0.15, 0.05, 0.0)
    world.step(100)
    _tip_block_side(world, block)  # 台面放倒（绕 X 90° 侧躺）
    tipped_q = world.block_pose(block).quaternion
    assert abs(rotate_vector(tipped_q, (0.0, 0.0, 1.0))[2]) < 0.5  # 前置：已翻倒

    # 拖拽到新 XY（yaw 传翻倒方块缓存投影 rz，与 web 面板拖拽提交一致）；
    # 目标点选台面空旷处，避开默认布局其他方块（此前 (-0.08, 0.12) 与 PURPLE
    # 角部重叠，沉降时被撞开 ~24mm 干扰位置断言）
    new_local = (-0.25, 0.05)
    world.set_block_pose(block, new_local[0], new_local[1], block.yaw)
    world.step(100)

    bx, by = world.table_to_base(new_local[0], new_local[1])
    after = world.block_pose(block)
    # 位置已平移（拖拽改变位置）
    assert after.x == pytest.approx(bx, abs=2e-3)
    assert after.y == pytest.approx(by, abs=2e-3)
    # 姿态保持翻倒：上方向向量 z 分量仍 < 0.5（未被静默扶正），四元数与翻倒前一致
    up_after = rotate_vector(after.quaternion, (0.0, 0.0, 1.0))
    assert abs(up_after[2]) < 0.5, "拖拽翻倒方块不应被静默扶正"
    assert after.quaternion == pytest.approx(tipped_q, abs=1e-3)
    # 底高仍贴台面（footprint 重算，拖到台面落高 0）
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)


def test_set_block_pose_tipped_block_rest_z_recomputed_on_plate() -> None:
    """拖拽翻倒方块落高按物理几何重算：从台面拖上板面，底面贴板面（thickness），
    姿态仍保持翻倒（不被扶正）。"""
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    world.set_block_pose(block, -0.15, 0.05, 0.0)
    world.step(100)
    _tip_block_side(world, block)
    tipped_q = world.block_pose(block).quaternion
    assert abs(rotate_vector(tipped_q, (0.0, 0.0, 1.0))[2]) < 0.5  # 前置：已翻倒

    # 拖到板面内（footprint 全落板矩形内），yaw 传投影 rz
    plate = world.tray.plate
    on_plate = (world.tray.x + 0.02, world.tray.y)
    world.set_block_pose(block, on_plate[0], on_plate[1], block.yaw)
    world.step(100)

    after = world.block_pose(block)
    up_after = rotate_vector(after.quaternion, (0.0, 0.0, 1.0))
    assert abs(up_after[2]) < 0.5, "拖拽翻倒方块不应被静默扶正"
    assert after.quaternion == pytest.approx(tipped_q, abs=1e-3)
    # 底高重算为板面厚度（物理几何：底面贴板面）
    assert block.z == pytest.approx(plate.thickness, abs=1e-3)
