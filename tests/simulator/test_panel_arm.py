# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板机械臂控制 + 场景锁 REST 契约测试（issue #457）。

FastAPI TestClient 直测 create_panel_app（注入同一 MotionExecutor 实例）：点动走
一步位姿变化（平移 mm / 旋转 °）、直达 FAST 挡到位、参数校验 400、未注入执行器
503、场景锁 409（拖拽类端点）与锁中臂可动、锁状态可读（视图载荷 + 独立端点）、
锁是会话态内存（新 app 实例回默认不锁）。运动经 MotionExecutor（与 TCP 通道共享
同一运动语义/串行锁），TCP 协议零改动（test_robot_server 一行未动兜底）。
"""

from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service

from robot_protocol.pose import quaternion_to_rpy
from simulator.motion.motion_executor import MotionExecutor
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig():
    """面板 + 注入同一 MotionExecutor（time_scale 加速，测试快跑）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    app = create_panel_app(world, make_capture_service(world), executor=executor)
    return world, executor, TestClient(app)


# ---------- 点动 ----------


def test_jog_translate_x_plus_moves_one_step(rig) -> None:
    """点动平移：X+ 10mm 走一步，位置 +0.01m、姿态不变。"""
    world, _executor, client = rig
    before = world.toolhead.flange
    response = client.post("/api/arm/jog", json={"axis": "x", "dir": 1, "step": 10.0, "gear": "FAST"})
    assert response.status_code == 200
    after = world.toolhead.flange
    assert after.x == pytest.approx(before.x + 0.01, abs=1e-9)
    assert (after.y, after.z) == pytest.approx((before.y, before.z), abs=1e-9)
    assert after.quaternion == pytest.approx(before.quaternion, abs=1e-9)


def test_jog_translate_z_minus_default_gear_and_step(rig) -> None:
    """点动默认参数：step 0.5、gear MEDIUM（未显式传）→ Z- 0.5mm。"""
    world, _executor, client = rig
    before = world.toolhead.flange
    response = client.post("/api/arm/jog", json={"axis": "z", "dir": -1})
    assert response.status_code == 200
    after = world.toolhead.flange
    assert after.z == pytest.approx(before.z - 0.0005, abs=1e-9)


def test_jog_rotate_rz_plus_updates_rpy(rig) -> None:
    """点动旋转：RZ+ 1° → 当前 RPY 的 yaw +1°（ROTATE_REL 同口径，平移不变）。"""
    world, _executor, client = rig
    before = world.toolhead.flange
    before_rpy = quaternion_to_rpy(before.quaternion)
    response = client.post("/api/arm/jog", json={"axis": "rz", "dir": 1, "step": 1.0, "gear": "FAST"})
    assert response.status_code == 200
    after = world.toolhead.flange
    after_rpy = quaternion_to_rpy(after.quaternion)
    assert after_rpy[2] == pytest.approx(before_rpy[2] + math.radians(1.0), abs=1e-6)
    assert (after.x, after.y, after.z) == pytest.approx((before.x, before.y, before.z), abs=1e-9)


def test_jog_bad_params_400(rig) -> None:
    """点动参数校验：未知轴 / dir 非法 / 未知挡位 / 非正步长 → 400。"""
    _world, _executor, client = rig
    assert client.post("/api/arm/jog", json={"axis": "w", "dir": 1}).status_code == 400
    assert client.post("/api/arm/jog", json={"axis": "x", "dir": 0}).status_code == 400
    assert client.post("/api/arm/jog", json={"axis": "x", "dir": 1, "gear": "TURBO"}).status_code == 400
    assert client.post("/api/arm/jog", json={"axis": "x", "dir": 1, "step": -1}).status_code == 400


def test_arm_endpoints_without_executor_503() -> None:
    """未注入 MotionExecutor 时机械臂端点返 503（既有 create_panel_app(world, renderer) 兼容）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, make_capture_service(world)))
    assert client.post("/api/arm/jog", json={"axis": "x", "dir": 1}).status_code == 503
    assert client.post("/api/arm/goto", json={"x": 0.0, "y": 0.0, "z": 0.3}).status_code == 503


# ---------- 直达 ----------


def test_goto_reaches_target_and_uses_fast_gear(rig) -> None:
    """直达：XYZ 米 + RPY 度（RX=180 → 朝下姿态 rpy_to_quaternion），固定 FAST 挡。"""
    world, executor, client = rig
    calls: list[str] = []
    original = executor.move_to

    async def spy(target, gear):
        calls.append(gear)
        return await original(target, gear)

    executor.move_to = spy  # type: ignore[method-assign]
    response = client.post(
        "/api/arm/goto",
        json={"x": -0.6, "y": 0.1, "z": 0.3, "rx": 180.0, "ry": 0.0, "rz": 0.0},
    )
    assert response.status_code == 200
    flange = world.toolhead.flange
    assert (flange.x, flange.y, flange.z) == pytest.approx((-0.6, 0.1, 0.3), abs=1e-9)
    # rx=180° → 朝下工作姿态 (0,1,0,0)
    assert flange.quaternion == pytest.approx((0.0, 1.0, 0.0, 0.0), abs=1e-9)
    assert calls == ["FAST"]


def test_goto_out_of_radius_409(rig) -> None:
    """直达越界：工作半径预检失败返 409，机械臂不动。"""
    world, _executor, client = rig
    before = world.toolhead.flange
    response = client.post("/api/arm/goto", json={"x": 2.0, "y": 0.0, "z": 0.0})
    assert response.status_code == 409
    assert world.toolhead.flange == before


# ---------- 场景锁 ----------


def test_scene_lock_default_unlocked_and_readable(rig) -> None:
    """场景锁默认不锁；独立端点可读 + 面板视图载荷携带 scene_locked（app 层附加）。"""
    _world, _executor, client = rig
    assert client.get("/api/scene/lock").json() == {"locked": False}
    assert client.get("/api/panel/view").json()["scene_locked"] is False


def test_scene_lock_rejects_drag_moves_409(rig) -> None:
    """场景锁 = 拖拽总闸：锁定后 blocks/tray/cards/workbench move 全部 409。"""
    _world, _executor, client = rig
    response = client.post("/api/scene/lock", json={"locked": True})
    assert response.status_code == 200
    assert response.json()["scene_locked"] is True
    assert client.get("/api/scene/lock").json() == {"locked": True}
    assert client.post("/api/blocks/red/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409
    assert client.post("/api/tray/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409
    assert client.post("/api/cards/1/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409
    assert client.post("/api/workbench/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409


def test_scene_lock_arm_still_movable(rig) -> None:
    """锁场景不锁臂：场景锁期间机械臂端点不受限（点动照常）。"""
    world, _executor, client = rig
    client.post("/api/scene/lock", json={"locked": True})
    before = world.toolhead.flange
    response = client.post("/api/arm/jog", json={"axis": "x", "dir": 1, "step": 5.0, "gear": "FAST"})
    assert response.status_code == 200
    assert world.toolhead.flange.x == pytest.approx(before.x + 0.005, abs=1e-9)


def test_scene_lock_and_workbench_lock_two_levels(rig) -> None:
    """两级叠加语义各自独立：场景锁 = 总闸；workbench.locked 默认 True 只锁工作台。"""
    world, _executor, client = rig
    # 工作台解锁 + 场景锁 → 工作台仍 409（总闸）
    client.post("/api/workbench/lock", json={"locked": False})
    client.post("/api/scene/lock", json={"locked": True})
    assert client.post("/api/workbench/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409
    # 场景解锁 + 工作台锁 → 工作台 409（workbench.locked），方块可拖
    client.post("/api/scene/lock", json={"locked": False})
    client.post("/api/workbench/lock", json={"locked": True})
    assert world.workbench.locked is True
    assert client.post("/api/workbench/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409
    assert client.post("/api/blocks/red/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 200


def test_scene_lock_is_per_app_session_state(rig) -> None:
    """锁是面板会话态内存：新 app 实例（模拟重启）回默认不锁；世界不受锁影响。"""
    world, _executor, client = rig
    client.post("/api/scene/lock", json={"locked": True})
    fresh_client = TestClient(
        create_panel_app(world, make_capture_service(world), executor=MotionExecutor(world, time_scale=100.0))
    )
    assert fresh_client.get("/api/scene/lock").json() == {"locked": False}
    # 同一世界换新 app 实例后，旧实例锁态仍在（锁属 app 实例而非世界）
    assert client.get("/api/scene/lock").json() == {"locked": True}
