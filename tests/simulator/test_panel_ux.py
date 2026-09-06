# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板 issue #503 端点测试：吸盘按钮、扶正、yaw 步进、拖拽钳制。

FastAPI TestClient 直测 create_panel_app：grip/release 端点直接调 SimWorld.grip()/
release()（与 TCP GRIP/RELEASE 同一底层实现），返回 {ok, holding, ...}；扶正与
yaw 步进受场景锁约束、被拒（持有中/锁定/未知目标/非法档位）返回 ok:false + 原因，
且注定失败的请求不打断在途 yaw 动画（issue #1109，ASGITransport 单循环并发）；
拖拽类端点（方块/托盘/任务卡）落点被钳制在围栏内，工作台自身拖拽不钳制。
"""

from __future__ import annotations

import asyncio
import math

import httpx
import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service
from sim_world_testkit import GRIP_Z, _descend_to, _down_pose, _grip_block, _tip_block_side

from robot_protocol.pose import rotate_vector
from simulator.web.app import create_panel_app
from simulator.world.entities import CARD_HALF_X, CARD_HALF_Y, BlockColor, BlockState
from simulator.world.layout import default_world
from simulator.world.world import TABLE_HALF_EXTENT


@pytest.fixture
def rig():
    world = default_world(seed=42)
    app = create_panel_app(world, make_capture_service(world))
    return world, TestClient(app)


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
    response = client.post("/api/panel/right_block", json={"color": "magenta"})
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


# ---------- 注定失败的请求不打断在途动画（issue #1109） ----------


def test_rejected_requests_do_not_interrupt_in_flight_animation(wait_until) -> None:
    """在途 yaw 动画 + 并发注定失败的请求：拒绝发生在打断登记/让位之前——非法档位
    rotate 与非法颜色 right_block 回 ok:false，在途动画完整走完回 interrupted:false
    （修复前 bump/stop 先于校验，动画被停在半程且无人续转）。

    TestClient 逐请求自建事件循环，并发在途动画须与被测端点同循环——用 ASGITransport
    在单一 asyncio.run 内并发（与 test_panel_app 的运动在途测试同手法）。"""
    world = default_world(seed=42)
    app = create_panel_app(world, make_capture_service(world))
    yaw0 = world.tray.yaw

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            rotate_task = asyncio.create_task(
                ac.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 45})
            )
            await wait_until(lambda: world.tray.yaw > yaw0 + math.radians(1))  # 前置：动画在途
            bad_rotate = await ac.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 10})
            assert bad_rotate.json()["ok"] is False
            assert "档位" in bad_rotate.json()["reason"]
            bad_right = await ac.post("/api/panel/right_block", json={"color": "magenta"})
            assert bad_right.json()["ok"] is False
            response = await rotate_task
            assert response.json() == {"ok": True, "interrupted": False}
            assert world.tray.yaw == pytest.approx(yaw0 + math.radians(45), abs=1e-6)

    asyncio.run(_run())


def test_right_all_rejected_while_holding_does_not_interrupt_animation(wait_until) -> None:
    """持有中的全部扶正必拒：拒绝判定前置到 stop_and_wait 之前，不打断在途动画。"""
    world = default_world(seed=42)
    app = create_panel_app(world, make_capture_service(world))
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    _grip_block(world, red)
    assert world.toolhead.holding is red
    yaw0 = world.tray.yaw

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            rotate_task = asyncio.create_task(
                ac.post("/api/panel/rotate_yaw", json={"target": "tray", "delta_deg": 45})
            )
            await wait_until(lambda: world.tray.yaw > yaw0 + math.radians(1))  # 前置：动画在途
            rejected = await ac.post("/api/panel/right_all_blocks")
            data = rejected.json()
            assert data["ok"] is False
            assert "持有" in data["reason"]
            response = await rotate_task
            assert response.json() == {"ok": True, "interrupted": False}
            assert world.tray.yaw == pytest.approx(yaw0 + math.radians(45), abs=1e-6)

    asyncio.run(_run())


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


# ---------- 一次一采图失败注入（#1403，裁判模式故障注入） ----------


class _FakeFailNextCapture:
    """一次一采图失败注入控制器替身：只记录 arm/armed 状态，不伪造 TCP 行为。"""

    def __init__(self) -> None:
        self.armed = False
        self.arm_calls = 0

    @property
    def fail_next_capture_armed(self) -> bool:
        return self.armed

    def arm_fail_next_capture(self) -> bool:
        self.armed = True
        self.arm_calls += 1
        return self.armed


def test_fail_next_capture_injected_and_query(rig) -> None:
    """注入路径：POST 置位 + GET 查询；未接线时 POST ok:false + 原因（不伪装成功）。"""
    world, client = rig  # 未注入控制器路径
    response = client.get("/api/panel/fail_next_capture")
    assert response.status_code == 200
    assert response.json() == {"armed": False}
    response = client.post("/api/panel/fail_next_capture")
    assert response.status_code == 200
    data = response.json()
    assert data["ok"] is False
    assert "未接线" in data["reason"]


def test_fail_next_capture_controller_roundtrip() -> None:
    """接线路径：控制器工厂被调用、arm 生效、查询反映置位（消费由 vision server 侧测试锁定）。"""
    world = default_world(seed=42)
    controller = _FakeFailNextCapture()
    app = create_panel_app(world, make_capture_service(world), fail_next_capture=lambda: controller)
    client = TestClient(app)
    assert client.get("/api/panel/fail_next_capture").json() == {"armed": False}
    assert controller.arm_calls == 0
    response = client.post("/api/panel/fail_next_capture")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "armed": True}
    assert controller.armed is True
    assert controller.arm_calls == 1
    assert client.get("/api/panel/fail_next_capture").json() == {"armed": True}
