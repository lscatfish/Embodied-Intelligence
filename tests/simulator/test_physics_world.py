# SPDX-License-Identifier: Apache-2.0
"""physics 引擎封装包单元测试（issue #444 票 02）。

覆盖票面 checklist：
1. 方块从 0.1m 高度自由落体，最终静止在台面（z=0）上，顶面 z≈方块边长；
2. 方块在台面上被施加水平速度后会滑动并因摩擦停下；
3. 两次相同初始条件 + 相同步数 → 末位姿逐位一致（确定性）；
4. add_box / add_plane / get_pose / set_pose / weld / unweld / contacts 各方法契约；
5. weld 后两体相对位姿锁定；unweld 后恢复自由；
6. contacts 能报告方块-台面接触（接触点/法向/穿透深度/接触力）。
"""

from __future__ import annotations

import time

import pytest

from robot_protocol.pose import RobotPose, quaternion_inverse, quaternion_multiply
from simulator.physics.ticker import PhysicsTicker
from simulator.physics.world import ContactReport, PhysicsWorld
from simulator.world.entities import BLOCK_EDGE_BY_COLOR, BlockColor

# 方块半边长 / 边长（默认 30mm 块；边长单一数据源 BLOCK_EDGE_BY_COLOR，#1421）
HALF = BLOCK_EDGE_BY_COLOR[BlockColor.RED] / 2.0
BLOCK_EDGE = BLOCK_EDGE_BY_COLOR[BlockColor.RED]
# 默认 500Hz 固定步长下的沉降步数（4 秒仿真，足够自由落体 + 弹跳稳定）
SETTLE_STEPS = 2000
# 方块质量（30mm 立方体，密度 1000 kg/m³）与重力
BLOCK_MASS = 0.027
GRAVITY = 9.81


def make_world(timestep: float = 0.002, z: float = 0.1) -> PhysicsWorld:
    """台面 + 悬空方块的最小场景（方块中心在 (0, 0, z)）。"""
    world = PhysicsWorld(timestep=timestep)
    world.add_plane("table", size=(0.5, 0.5, 0.01))
    world.add_box("block", size=(HALF, HALF, HALF), pose=RobotPose(z=z))
    return world


# ---------- checklist 1：自由落体静止台面 ----------


def test_free_fall_rests_on_table() -> None:
    world = make_world()
    world.step(SETTLE_STEPS)
    pose = world.get_pose("block")
    # 垂直下落无水平漂移
    assert pose.x == pytest.approx(0.0, abs=1e-9)
    assert pose.y == pytest.approx(0.0, abs=1e-9)
    # 静止台面：中心 z = 半边长
    assert pose.z == pytest.approx(HALF, abs=1e-3)
    # 顶面 z ≈ 方块边长
    assert pose.z + HALF == pytest.approx(BLOCK_EDGE, abs=1e-3)


# ---------- checklist 2：水平推动滑动摩擦停下 ----------


def test_horizontal_push_slides_and_stops() -> None:
    world = make_world()
    world.set_pose("block", RobotPose(z=HALF))
    world.set_velocity("block", linear=(0.5, 0.0, 0.0))
    world.step(3000)
    pose = world.get_pose("block")
    # 沿 X 滑出一段后停下
    assert pose.x > 0.005
    assert pose.y == pytest.approx(0.0, abs=1e-6)
    assert pose.z == pytest.approx(HALF, abs=1e-3)
    # 因摩擦停下：继续步进 X 不再增长
    x_stop = pose.x
    world.step(200)
    assert world.get_pose("block").x == pytest.approx(x_stop, abs=1e-6)


# ---------- checklist 3：确定性逐位一致 ----------


def test_deterministic_bitwise_reproducible() -> None:
    def run() -> tuple[float, ...]:
        world = make_world()
        world.set_pose("block", RobotPose(x=0.05, y=-0.02, z=0.08))
        world.set_velocity("block", linear=(0.3, 0.1, -0.2), angular=(0.0, 0.0, 1.0))
        world.step(1500)
        pose = world.get_pose("block")
        return (pose.x, pose.y, pose.z, pose.qw, pose.qx, pose.qy, pose.qz)

    assert run() == run()  # 逐位一致


# ---------- checklist 4：各方法契约 ----------


def test_add_and_duplicate_name_contract() -> None:
    world = PhysicsWorld()
    world.add_plane("table")
    with pytest.raises(ValueError):
        world.add_plane("table")  # 重名
    with pytest.raises(ValueError):
        world.add_box("", size=(HALF, HALF, HALF))  # 空名
    world.add_box("block", size=(HALF, HALF, HALF))
    with pytest.raises(ValueError):
        world.add_box("block", size=(HALF, HALF, HALF))  # 重名
    assert world.bodies() == ["block"]


def test_get_set_pose_roundtrip() -> None:
    world = make_world()
    target = RobotPose(x=0.1, y=-0.05, z=0.2, qw=0.70710678, qx=0.0, qy=0.0, qz=0.70710678)
    world.set_pose("block", target)
    pose = world.get_pose("block")
    assert pose.x == pytest.approx(target.x, abs=1e-9)
    assert pose.y == pytest.approx(target.y, abs=1e-9)
    assert pose.z == pytest.approx(target.z, abs=1e-9)
    assert pose.quaternion == pytest.approx(target.quaternion, abs=1e-9)
    # 静态台面不可读/不可设位姿；未知名抛 KeyError
    with pytest.raises(KeyError):
        world.get_pose("table")
    with pytest.raises(KeyError):
        world.set_pose("table", RobotPose())
    with pytest.raises(KeyError):
        world.get_pose("missing")
    with pytest.raises(KeyError):
        world.set_velocity("missing", linear=(1.0, 0.0, 0.0))


def test_step_advances_sim_time() -> None:
    world = make_world()
    t0 = world.sim_time
    world.step(10)
    assert world.sim_time == pytest.approx(t0 + 10 * world.timestep)
    with pytest.raises(ValueError):
        world.step(0)


def test_weld_contract_errors() -> None:
    world = make_world()
    with pytest.raises(KeyError):
        world.weld("block", "missing")
    with pytest.raises(ValueError):
        world.weld("block", "block")  # 自焊
    with pytest.raises(ValueError):
        world.unweld("block", "block")
    with pytest.raises(KeyError):
        world.weld("table", "block")  # 静态台面不可焊
    world.add_box("other", size=(HALF, HALF, HALF), pose=RobotPose(z=0.05))
    with pytest.raises(ValueError):
        world.unweld("block", "other")  # 从未焊接


# ---------- checklist 5：weld 相对位姿锁定 / unweld 恢复自由 ----------


def test_weld_locks_relative_pose() -> None:
    world = PhysicsWorld()
    world.add_plane("table")
    world.add_box("a", size=(HALF, HALF, HALF), pose=RobotPose(z=0.05))
    world.add_box("b", size=(HALF, HALF, HALF), pose=RobotPose(x=0.1, z=0.05))
    world.weld("a", "b")
    # 两体相同速度整体平移 + 共同落地：相对位姿应严格锁定（weld 移除相对自由度）
    world.set_velocity("a", linear=(1.0, 0.0, 0.0))
    world.set_velocity("b", linear=(1.0, 0.0, 0.0))
    pa0, pb0 = world.get_pose("a"), world.get_pose("b")
    offset0 = (pb0.x - pa0.x, pb0.y - pa0.y, pb0.z - pa0.z)
    relq0 = quaternion_multiply(quaternion_inverse(pa0.quaternion), pb0.quaternion)
    world.step(500)
    pa1, pb1 = world.get_pose("a"), world.get_pose("b")
    offset1 = (pb1.x - pa1.x, pb1.y - pa1.y, pb1.z - pa1.z)
    relq1 = quaternion_multiply(quaternion_inverse(pa1.quaternion), pb1.quaternion)
    assert offset1 == pytest.approx(offset0, abs=1e-4)
    assert relq1 == pytest.approx(relq0, abs=1e-5)


def test_unweld_restores_freedom() -> None:
    world = PhysicsWorld()
    world.add_plane("table")
    world.add_box("a", size=(HALF, HALF, HALF), pose=RobotPose(z=0.05))
    world.add_box("b", size=(HALF, HALF, HALF), pose=RobotPose(x=0.1, z=0.05))
    world.weld("a", "b")
    world.unweld("a", "b")
    # 解除后两体各自自由：只给 a 水平速度，b 不受牵动
    # a 已在台面（z=HALF）滑动，落点 ~0.06m，不会撞到 x=0.1 的 b
    world.set_pose("a", RobotPose(z=HALF))
    world.set_pose("b", RobotPose(x=0.1, z=HALF))
    world.set_velocity("a", linear=(1.0, 0.0, 0.0))
    world.step(300)
    pa, pb = world.get_pose("a"), world.get_pose("b")
    assert pa.x > 0.03  # a 被推出
    assert pa.x < 0.095  # 且未撞到 b
    assert pb.x == pytest.approx(0.1, abs=0.01)  # b 基本原位


# ---------- checklist 6：contacts 报告方块-台面接触 ----------


def test_contacts_empty_while_block_in_air() -> None:
    world = make_world()
    assert world.contacts() == []


def test_contacts_reports_block_table_contact() -> None:
    world = make_world()
    world.step(SETTLE_STEPS)
    contacts = world.contacts()
    assert contacts
    block_contacts = [c for c in contacts if {c.geom_a, c.geom_b} == {"block", "table"}]
    assert block_contacts
    for c in block_contacts:
        assert isinstance(c, ContactReport)
        # 法向 +Z（台面 → 方块）；接触点在台面高度；穿透深度非负
        assert c.normal == pytest.approx((0.0, 0.0, 1.0))
        assert c.position[2] == pytest.approx(0.0, abs=1e-3)
        assert c.penetration >= 0.0
    # 总法向接触力 ≈ 方块重力
    total_force = sum(c.normal_force for c in block_contacts)
    assert total_force == pytest.approx(BLOCK_MASS * GRAVITY, rel=0.02)


# ---------- 常驻 tick 薄驱动（本票交付物之一） ----------


def test_ticker_start_stop_advances_world() -> None:
    world = make_world()
    ticker = PhysicsTicker(world)
    assert not ticker.running
    ticker.start(hz=200)
    try:
        time.sleep(0.3)
        assert ticker.running
        assert world.sim_time > 0.05  # 后台已在推进仿真时间
    finally:
        ticker.stop()
    assert not ticker.running
    t_stop = world.sim_time
    time.sleep(0.05)
    assert world.sim_time == pytest.approx(t_stop, abs=1e-6)  # 停止后不再推进


def test_ticker_double_start_raises() -> None:
    world = make_world()
    ticker = PhysicsTicker(world)
    ticker.start(hz=100)
    try:
        with pytest.raises(RuntimeError):
            ticker.start(hz=100)
    finally:
        ticker.stop()
