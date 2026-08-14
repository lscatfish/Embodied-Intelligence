"""仿真世界模型测试：坐标换算、弹簧语义、抓放、随机布局、快照、工作半径。"""

import json
import math

import pytest

from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion
from embodied_agent.simulator import (
    RELEASE_POS_JITTER,
    RELEASE_YAW_JITTER,
    SUCTION_MAX_COMPRESSION,
    SUCTION_MIN_SEAL_COMPRESSION,
    SUCTION_REST_LENGTH,
    WORK_RADIUS,
    BlockColor,
    BlockState,
    EmptyGripperError,
    GripperBusyError,
    SpringOverCompressionError,
    SuctionSpring,
    WorkRadiusExceededError,
    default_world,
)

# 抓取时法兰高度：台面 z=0 + 方块边长 0.03 = 方块顶面；flange_z=0.07 时压缩量 = 0.03-(0.07-0.06) = 0.02 ≥ 密封量
GRIP_Z = 0.07


def _down_pose(x: float, y: float, z: float, yaw: float = 0.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(math.pi, 0.0, yaw)
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


def _block_base_xy(world, block) -> tuple[float, float]:
    return world.table_to_base(block.x, block.y)


def _grip_block(world, block) -> None:
    """把法兰移到方块正上方并吸取（前置成功断言）。"""
    bx, by = _block_base_xy(world, block)
    world.move_flange(_down_pose(bx, by, GRIP_Z))
    assert world.grip() is block


# ---------- 坐标换算 ----------


def test_coordinate_transform_roundtrip() -> None:
    world = default_world()
    world.workbench.x, world.workbench.y, world.workbench.yaw = -0.4, 0.3, 0.7
    for x, y in [(0.0, 0.0), (0.12, -0.05), (-0.2, 0.18), (0.3, 0.3)]:
        bx, by = world.table_to_base(x, y)
        rx, ry = world.base_to_table(bx, by)
        assert rx == pytest.approx(x, abs=1e-12)
        assert ry == pytest.approx(y, abs=1e-12)


def test_yaw_transform_roundtrip() -> None:
    world = default_world()
    world.workbench.yaw = -1.2
    assert world.base_yaw_to_table(world.table_yaw_to_base(0.5)) == pytest.approx(0.5)
    # 工作台 yaw=0 时局部系与基系重合
    world.workbench.yaw = 0.0
    assert world.table_to_base(0.1, 0.2) == pytest.approx((world.workbench.x + 0.1, world.workbench.y + 0.2))


# ---------- 弹簧语义 ----------


def test_spring_no_contact_when_flange_high() -> None:
    spring = SuctionSpring()
    contact = spring.contact(flange_z=0.5, surface_z=0.03)
    assert contact.compression == 0.0
    assert contact.tip_z == pytest.approx(0.5 - SUCTION_REST_LENGTH)
    assert not spring.is_sealed(contact.compression)


def test_spring_min_seal_boundary() -> None:
    spring = SuctionSpring()
    # 压缩量恰好 = 最小密封量：0.0 - (flange_z - 0.06) = 0.01 → flange_z = 0.05
    surface_z = 0.0
    flange_z = surface_z + SUCTION_REST_LENGTH - SUCTION_MIN_SEAL_COMPRESSION
    contact = spring.contact(flange_z=flange_z, surface_z=surface_z)
    assert contact.compression == pytest.approx(SUCTION_MIN_SEAL_COMPRESSION)
    assert contact.tip_z == pytest.approx(surface_z)
    assert spring.is_sealed(contact.compression)
    # 法兰再高 1mm：压缩量跌破最小密封量 → 不密封
    contact_above = spring.contact(flange_z=flange_z + 0.001, surface_z=surface_z)
    assert not spring.is_sealed(contact_above.compression)


def test_spring_max_compression_boundary() -> None:
    spring = SuctionSpring()
    # 压缩量恰好 = 最大压缩量：0.03 - (flange_z - 0.06) = 0.08 → flange_z = 0.01
    flange_z = 0.03 + SUCTION_REST_LENGTH - SUCTION_MAX_COMPRESSION
    contact = spring.contact(flange_z=flange_z, surface_z=0.03)
    assert contact.compression == pytest.approx(SUCTION_MAX_COMPRESSION)
    # 再低一点即超限 → 物理不可达抛异常
    with pytest.raises(SpringOverCompressionError):
        spring.contact(flange_z=flange_z - 1e-6, surface_z=0.03)


# ---------- 吸取 ----------


def test_grip_success_and_block_follows_flange() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    # 故意带 5mm 偏移（在阈值半径 10mm 内），验证跟随旋转语义
    world.move_flange(_down_pose(bx + 0.005, by, GRIP_Z))
    assert world.grip() is block
    assert block.state is BlockState.GRIPPED
    assert world.toolhead.holding is block
    # 平移 +0.1 并绕 Z 转 0.3rad：方块按 rz 差值旋转偏移跟随
    world.move_flange(_down_pose(bx + 0.005 + 0.1, by + 0.02, 0.3, yaw=0.3))
    nbx, nby = _block_base_xy(world, block)
    assert nbx == pytest.approx(bx + 0.1 + 0.005 - 0.005 * math.cos(0.3), abs=1e-9)
    assert nby == pytest.approx(by + 0.02 - 0.005 * math.sin(0.3), abs=1e-9)


def test_grip_miss_out_of_radius() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    world.move_flange(_down_pose(bx + 0.05, by, GRIP_Z))
    assert world.grip() is None
    assert block.state is BlockState.ON_TABLE
    assert world.toolhead.holding is None


def test_grip_miss_insufficient_compression() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    # 法兰悬在 0.5m：弹簧无压缩，密封不足 → 未吸到（正常业务结果，不报错）
    world.move_flange(_down_pose(bx, by, 0.5))
    assert world.grip() is None
    assert block.state is BlockState.ON_TABLE


def test_grip_twice_raises() -> None:
    world = default_world(seed=1)
    _grip_block(world, world.blocks[0])
    with pytest.raises(GripperBusyError):
        world.grip()


# ---------- 放下与落槽判定 ----------


def test_release_into_matching_slot() -> None:
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    _grip_block(world, block)
    cx, cy = world.tray.slot_center(BlockColor.RED)
    bx, by = world.table_to_base(cx, cy)
    world.move_flange(_down_pose(bx, by, 0.2))
    result = world.release()
    assert result.block_color is BlockColor.RED
    assert result.slot_color is BlockColor.RED
    assert result.color_matched is True
    assert block.state is BlockState.IN_SLOT
    assert world.toolhead.holding is None
    # 落点微扰有界
    assert abs(result.x - cx) <= RELEASE_POS_JITTER + 1e-12
    assert abs(result.y - cy) <= RELEASE_POS_JITTER + 1e-12
    assert abs(result.yaw) <= RELEASE_YAW_JITTER + 1e-12


def test_release_into_wrong_color_slot_allowed() -> None:
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    _grip_block(world, block)
    # 红块放进蓝槽：允许放错，color_matched=False 暴露 agent 逻辑错误
    cx, cy = world.tray.slot_center(BlockColor.BLUE)
    bx, by = world.table_to_base(cx, cy)
    world.move_flange(_down_pose(bx, by, 0.2))
    result = world.release()
    assert result.slot_color is BlockColor.BLUE
    assert result.color_matched is False
    assert block.state is BlockState.IN_SLOT


def test_release_outside_tray() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    # 落在台面空处（工作台局部原点，托盘在局部 +X 侧覆盖不到）
    bx, by = world.table_to_base(0.0, 0.0)
    world.move_flange(_down_pose(bx, by, 0.2))
    result = world.release()
    assert result.slot_color is None
    assert result.color_matched is None
    assert block.state is BlockState.ON_TABLE


def test_release_without_holding_raises() -> None:
    world = default_world(seed=1)
    with pytest.raises(EmptyGripperError):
        world.release()


# ---------- 随机布局 ----------


def test_randomize_layout_same_seed_reproducible() -> None:
    w1 = default_world()
    w1.randomize_layout(42)
    w2 = default_world()
    w2.randomize_layout(42)
    assert w1.snapshot() == w2.snapshot()


def test_randomize_layout_different_seed_differs() -> None:
    w1 = default_world()
    w1.randomize_layout(42)
    w2 = default_world()
    w2.randomize_layout(43)
    snap1, snap2 = w1.snapshot(), w2.snapshot()
    assert snap1["workbench"] != snap2["workbench"] or snap1["blocks"] != snap2["blocks"]


def test_randomize_layout_keeps_blocks_on_table() -> None:
    world = default_world(seed=1)
    _grip_block(world, world.blocks[0])
    world.randomize_layout(7)
    assert world.toolhead.holding is None
    assert all(b.state is BlockState.ON_TABLE for b in world.blocks)


# ---------- 快照 ----------


def test_snapshot_json_serializable() -> None:
    world = default_world(seed=1)
    text = json.dumps(world.snapshot())
    assert isinstance(text, str)
    snap = world.snapshot()
    assert snap["workbench"]["locked"] is True
    assert len(snap["blocks"]) == 6
    assert len(snap["tray"]["slots"]) == 6
    assert len(snap["task_cards"]) == 2
    assert snap["toolhead"]["holding"] is None


# ---------- 工作半径 ----------


def test_move_flange_out_of_reach_raises() -> None:
    world = default_world(seed=1)
    with pytest.raises(WorkRadiusExceededError):
        world.move_flange(_down_pose(0.8, 0.5, 0.0))


def test_move_flange_within_reach_ok() -> None:
    world = default_world(seed=1)
    # 到基座原点距离 sqrt(0.64+0.09+0.01) ≈ 0.86 < 0.8865
    pose = _down_pose(0.8, 0.3, 0.1)
    world.move_flange(pose)
    assert world.toolhead.flange is pose
    assert math.sqrt(pose.x**2 + pose.y**2 + pose.z**2) <= WORK_RADIUS
