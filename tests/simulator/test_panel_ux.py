# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板 issue #503 端点测试：吸盘按钮、扶正、yaw 步进、拖拽钳制。

FastAPI TestClient 直测 create_panel_app：grip/release 端点直接调 SimWorld.grip()/
release()（与 TCP GRIP/RELEASE 同一底层实现），返回 {ok, holding, ...}；扶正与
yaw 步进受场景锁约束、被拒（持有中/锁定/未知目标/非法档位）返回 ok:false + 原因；
拖拽类端点（方块/托盘/任务卡）落点被钳制在围栏内，工作台自身拖拽不钳制。
"""

from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service

from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion
from simulator.web.app import create_panel_app
from simulator.world.entities import CARD_HALF_X, CARD_HALF_Y, BlockColor, BlockState
from simulator.world.layout import default_world
from simulator.world.world import TABLE_HALF_EXTENT

# 抓取时法兰高度（与 test_world_model 同口径）
GRIP_Z = 0.07


def _down_pose(x: float, y: float, z: float, yaw: float = 0.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(math.pi, 0.0, yaw)
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


def _descend_to(world, x: float, y: float, z: float) -> None:
    world.move_flange(_down_pose(x, y, 0.2))
    world.move_flange(_down_pose(x, y, z))


@pytest.fixture
def rig():
    world = default_world(seed=42)
    app = create_panel_app(world, make_capture_service(world))
    return world, TestClient(app)


def _tip_block_side(world, block) -> None:
    """把方块在台面放倒（绕 X 转 90° 侧躺）并沉降。"""
    pose = world.block_pose(block)
    half = block.edge / 2.0
    q = rpy_to_quaternion(math.pi / 2, 0.0, 0.0)
    world.physics.set_pose(
        world.block_body(block),
        RobotPose(x=pose.x, y=pose.y, z=half, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
    )
    world.step(2000)


# ---------- 吸盘按钮（与 TCP GRIP/RELEASE 同一底层实现） ----------


def test_grip_endpoint_success_and_holding(rig) -> None:
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    response = client.post("/api/panel/grip")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["holding"] == "red"
    assert data["pump_on"] is True
    assert world.toolhead.holding is block
    assert block.state is BlockState.GRIPPED


def test_grip_endpoint_miss_not_ok(rig) -> None:
    """法兰悬高（泵开未接触）：开泵 ok 恒 True（开关动作不会失败）、holding 为 None、
    pump_on 为 True——泵开着未吸到不报错（issue #508 US 3）。"""
    world, client = rig
    world.move_flange(_down_pose(0.0, 0.0, 0.5))
    response = client.post("/api/panel/grip")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["holding"] is None
    assert data["pump_on"] is True
    assert world.toolhead.holding is None


def test_release_endpoint_after_grip(rig) -> None:
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    client.post("/api/panel/grip")
    response = client.post("/api/panel/release")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["holding"] is None
    assert data["pump_on"] is False
    assert world.toolhead.holding is None
    assert block.state is BlockState.ON_TABLE


def test_grip_endpoint_twice_idempotent(rig) -> None:
    """已持有再开泵：幂等两次 ok 恒 True、holding 不变（泵开关模型无 GripperBusyError 报错）。

    grip() 返回当前持有（spec 决策 8「holding 为当前持有色」）——第二次响应 holding
    仍为持有色，不会误判为「未持有」。
    """
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    first = client.post("/api/panel/grip").json()
    assert first["ok"] is True and first["holding"] == "red"
    second = client.post("/api/panel/grip").json()
    assert second["ok"] is True
    assert second["holding"] == "red"
    assert world.toolhead.holding is block
    assert block.state is BlockState.GRIPPED


def test_release_endpoint_empty_gripper_idempotent(rig) -> None:
    """空泵释放：幂等 ok 恒 True、pump_on 为 False（泵开关模型无 EmptyGripperError 报错）。"""
    _world, client = rig
    response = client.post("/api/panel/release")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["holding"] is None
    assert data["pump_on"] is False


def test_panel_view_toolhead_pump_on_toggles(rig) -> None:
    """panel_view 的 toolhead 段含 pump_on 且随开关翻转；对外 snapshot 不含 pump_on（协议冻结）。"""
    world, client = rig
    view = client.get("/api/panel/view").json()
    assert "pump_on" in view["toolhead"]
    assert view["toolhead"]["pump_on"] is False
    snap = client.get("/api/snapshot").json()
    assert "pump_on" not in snap["toolhead"]
    # 开泵后：panel_view 翻转，snapshot 字段集不变
    world.move_flange(_down_pose(0.0, 0.0, 0.5))
    client.post("/api/panel/grip")
    view2 = client.get("/api/panel/view").json()
    assert view2["toolhead"]["pump_on"] is True
    snap2 = client.get("/api/snapshot").json()
    assert "pump_on" not in snap2["toolhead"]


def test_scene_lock_does_not_block_grip(rig) -> None:
    """锁场景不锁臂：吸盘按钮是机械臂操作，场景锁定下仍可吸取。"""
    world, client = rig
    client.post("/api/scene/lock", json={"locked": True})
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    assert client.post("/api/panel/grip").json()["ok"] is True


# ---------- 扶正端点 ----------


def test_right_block_endpoint(rig) -> None:
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    _tip_block_side(world, block)
    up = rotate_vector(world.block_pose(block).quaternion, (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.5  # 前置：已侧躺
    response = client.post("/api/panel/right_block", json={"color": "red"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    up2 = rotate_vector(world.block_pose(block).quaternion, (0.0, 0.0, 1.0))
    assert up2[2] > 0.99


def test_right_block_endpoint_unknown_color_not_ok(rig) -> None:
    _world, client = rig
    response = client.post("/api/panel/right_block", json={"color": "cyan"})
    assert response.status_code == 200
    assert response.json()["ok"] is False


def test_right_all_blocks_endpoint(rig) -> None:
    world, client = rig
    for block in world.blocks:
        _tip_block_side(world, block)
    response = client.post("/api/panel/right_all_blocks")
    assert response.status_code == 200
    assert response.json()["ok"] is True
    for block in world.blocks:
        up = rotate_vector(world.block_pose(block).quaternion, (0.0, 0.0, 1.0))
        assert up[2] > 0.99


def test_right_block_endpoint_rejected_while_holding(rig) -> None:
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, GRIP_Z)
    client.post("/api/panel/grip")
    response = client.post("/api/panel/right_block", json={"color": "red"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "持有" in response.json()["reason"]


# ---------- yaw 步进端点 ----------


def test_rotate_yaw_endpoint_block(rig) -> None:
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    before = block.yaw
    response = client.post("/api/panel/rotate_yaw", json={"target": "block:red", "delta_deg": 45})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert block.yaw == pytest.approx(before + math.radians(45), abs=1e-3)


def test_rotate_yaw_endpoint_tray(rig) -> None:
    world, client = rig
    before = world.tray.yaw
    response = client.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": -5})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert world.tray.yaw == pytest.approx(before + math.radians(-5), abs=1e-6)


def test_rotate_yaw_endpoint_returns_after_animation(rig) -> None:
    """返回即到位契约（issue #561）：45° 分步动画（默认 90°/s → 0.5s）在请求内推进
    完整后才返回——响应到达时世界已在终态，未被中断 interrupted 为 False。"""
    world, client = rig
    before = world.tray.yaw
    response = client.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 45})
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is True
    assert data["interrupted"] is False
    assert world.tray.yaw == pytest.approx(before + math.radians(45), abs=1e-6)


def test_rotate_yaw_endpoint_card(rig) -> None:
    world, client = rig
    card = next(c for c in world.task_cards if c.slot_index == 2)
    before = card.yaw
    response = client.post("/api/panel/rotate_yaw", json={"target": "card:2", "delta_deg": 45})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert card.yaw == pytest.approx(before + math.radians(45), abs=1e-9)


def test_rotate_yaw_endpoint_bad_delta_not_ok(rig) -> None:
    _world, client = rig
    response = client.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 10})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "档位" in response.json()["reason"]


def test_rotate_yaw_endpoint_unknown_target_not_ok(rig) -> None:
    _world, client = rig
    response = client.post("/api/panel/rotate_yaw", json={"target": "car:1", "delta_deg": 5})
    assert response.status_code == 200
    assert response.json()["ok"] is False


# ---------- 场景锁约束（扶正/yaw 步进与拖拽同一拦截） ----------


def test_scene_lock_rejects_right_and_rotate(rig) -> None:
    _world, client = rig
    client.post("/api/scene/lock", json={"locked": True})
    response = client.post("/api/panel/right_all_blocks")
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "锁定" in response.json()["reason"]
    response = client.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 5})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "锁定" in response.json()["reason"]
    # 解锁后恢复
    client.post("/api/scene/lock", json={"locked": False})
    assert client.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 5}).json()["ok"] is True


# ---------- 拖拽钳制端点（落点钳到围栏内） ----------


def test_move_block_clamped_to_fence(rig) -> None:
    world, client = rig
    response = client.post("/api/blocks/red/move", json={"x": 5.0, "y": 5.0, "yaw": 0.0})
    assert response.status_code == 200
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    limit = TABLE_HALF_EXTENT - block.edge / 2.0
    assert block.x == pytest.approx(limit, abs=1e-9)
    assert block.y == pytest.approx(limit, abs=1e-9)


def test_move_block_inside_fence_unchanged(rig) -> None:
    world, client = rig
    response = client.post("/api/blocks/red/move", json={"x": -0.15, "y": 0.05, "yaw": 0.3})
    assert response.status_code == 200
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    assert (block.x, block.y) == pytest.approx((-0.15, 0.05))


def test_move_tray_clamped_to_fence(rig) -> None:
    world, client = rig
    response = client.post("/api/tray/move", json={"x": 5.0, "y": -5.0, "yaw": 0.0})
    assert response.status_code == 200
    plate = world.tray.plate
    assert world.tray.x == pytest.approx(TABLE_HALF_EXTENT - plate.half_x, abs=1e-9)
    assert world.tray.y == pytest.approx(-(TABLE_HALF_EXTENT - plate.half_y), abs=1e-9)


def test_move_card_clamped_to_fence(rig) -> None:
    world, client = rig
    response = client.post("/api/cards/1/move", json={"x": 9.0, "y": 0.0, "yaw": 0.0})
    assert response.status_code == 200
    card = next(c for c in world.task_cards if c.slot_index == 1)
    assert card.x == pytest.approx(TABLE_HALF_EXTENT - CARD_HALF_X, abs=1e-9)
    assert card.y == pytest.approx(0.0, abs=1e-9)
    # 卡 2 半宽 CARD_HALF_Y 参与另一轴钳制
    response = client.post("/api/cards/2/move", json={"x": 0.0, "y": 9.0, "yaw": 0.0})
    card2 = next(c for c in world.task_cards if c.slot_index == 2)
    assert card2.y == pytest.approx(TABLE_HALF_EXTENT - CARD_HALF_Y, abs=1e-9)


def test_workbench_move_not_clamped(rig) -> None:
    """工作台自身拖拽不钳制（可正常摆位，围栏随之移动）。"""
    world, client = rig
    client.post("/api/workbench/lock", json={"locked": False})
    response = client.post("/api/workbench/move", json={"x": 1.5, "y": 0.0, "yaw": 0.0})
    assert response.status_code == 200
    assert world.workbench.x == pytest.approx(1.5)
