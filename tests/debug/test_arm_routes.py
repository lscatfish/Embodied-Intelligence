"""机械臂调试路由测试（/api/debug/arm/*）。

HTTP 接缝：TestClient + mock RobotService/WaypointManager，复用
tests/gui/test_debug_routes.py 的 MagicMock(gui) 模式。只测外部 HTTP 行为。
"""

from __future__ import annotations

import math
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.debug.router import create_debug_router
from embodied_agent.robot.pose import RobotPose


def _make_client(*, connected=True, pose=None, waypoints=None):
    """构造 TestClient + mock gui。pose 默认一个安全位姿。"""
    gui = MagicMock()
    gui._orchestrator = MagicMock()
    ctx = gui._orchestrator.ctx
    robot = ctx.robot
    robot.is_connected = connected
    robot.probe = AsyncMock(return_value=connected)
    robot.get_pose = AsyncMock(return_value=pose or RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    robot.move_rel = AsyncMock(return_value=True)
    robot.rotate_rel = AsyncMock(return_value=True)
    robot.set_speed = AsyncMock(return_value=True)
    robot.goto_waypoint = AsyncMock(return_value=True)
    robot.stop = AsyncMock(return_value=True)
    robot.go_home = AsyncMock(return_value=True)
    robot.grip = AsyncMock(return_value=True)
    robot.release = AsyncMock(return_value=True)
    robot.light = AsyncMock(return_value=True)
    gui.waypoints = waypoints if waypoints is not None else MagicMock()
    app = FastAPI()
    app.include_router(create_debug_router(gui))
    return TestClient(app), gui


class TestArmPose:
    """GET /api/debug/arm/pose：返回位姿（米 + 四元数 + RPY 度）。"""

    def test_pose_returns_fields_in_meters_and_degrees(self):
        client, gui = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
        resp = client.get("/api/debug/arm/pose")
        assert resp.status_code == 200
        data = resp.json()
        assert data["x"] == pytest.approx(0.3)
        assert data["y"] == pytest.approx(-0.2)
        assert data["z"] == pytest.approx(0.15)
        assert data["qw"] == pytest.approx(1.0)
        assert data["qx"] == pytest.approx(0.0)
        assert data["qy"] == pytest.approx(0.0)
        assert data["qz"] == pytest.approx(0.0)
        # qw=1 单位四元数 -> RPY 全 0 度
        assert data["rx_deg"] == pytest.approx(0.0)
        assert data["ry_deg"] == pytest.approx(0.0)
        assert data["rz_deg"] == pytest.approx(0.0)
        gui._orchestrator.ctx.robot.get_pose.assert_awaited_once()

    def test_pose_agent_not_started_503(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui))
        client = TestClient(app)
        resp = client.get("/api/debug/arm/pose")
        assert resp.status_code == 503


class TestArmJog:
    """POST /api/debug/arm/jog：点按一步（含软限幅）。step 平移轴=mm，旋转轴=度。"""

    def test_jog_translate_x_calls_move_rel_in_meters(self):
        client, gui = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        robot = gui._orchestrator.ctx.robot
        robot.move_rel.assert_awaited_once()
        assert robot.move_rel.call_args.args == pytest.approx([0.01, 0.0, 0.0])  # 10mm -> 0.01m

    def test_jog_rotate_roll_calls_rotate_rel_in_radians(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "roll", "dir": 1, "step": 5})
        assert resp.status_code == 200
        robot = gui._orchestrator.ctx.robot
        robot.rotate_rel.assert_awaited_once()
        args = robot.rotate_rel.call_args.args
        assert args[0] == pytest.approx(math.radians(5))  # 5度 -> 弧度
        assert args[1] == pytest.approx(0.0)
        assert args[2] == pytest.approx(0.0)

    def test_jog_negative_dir_y(self):
        client, gui = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/jog", json={"axis": "y", "dir": -1, "step": 20})
        assert resp.status_code == 200
        assert gui._orchestrator.ctx.robot.move_rel.call_args.args == pytest.approx([0.0, -0.02, 0.0])

    def test_jog_soft_limit_xy_radius_rejected(self):
        # x=0.84 接近半径 0.85，X+ 50mm -> 目标 0.89 越界 -> 400，不调 move_rel
        client, gui = _make_client(pose=RobotPose(x=0.84, y=0.0, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 50})
        assert resp.status_code == 400
        gui._orchestrator.ctx.robot.move_rel.assert_not_awaited()

    def test_jog_soft_limit_z_lower_rejected(self):
        # z=0.01 接近下限 0.0，Z- 20mm -> 目标 -0.01 越界 -> 400
        client, gui = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.01, qw=1.0))
        resp = client.post("/api/debug/arm/jog", json={"axis": "z", "dir": -1, "step": 20})
        assert resp.status_code == 400
        gui._orchestrator.ctx.robot.move_rel.assert_not_awaited()

    def test_jog_rotate_not_soft_limited(self):
        # 旋转轴不限位姿软限幅，正常调用 rotate_rel
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "yaw", "dir": -1, "step": 30})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.rotate_rel.assert_awaited_once()

    def test_jog_invalid_axis_400(self):
        client, _ = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "foo", "dir": 1, "step": 10})
        assert resp.status_code == 400

    def test_jog_invalid_dir_400(self):
        client, _ = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 2, "step": 10})
        assert resp.status_code == 400


class TestArmJogStop:
    """POST /api/debug/arm/jog_stop：长按松手即停（透传 robot.stop）。

    长按连续由前端定时循环调 /jog 实现，松手时前端停循环并调本端点下发 STOP。
    """

    def test_jog_stop_calls_robot_stop(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/jog_stop")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        gui._orchestrator.ctx.robot.stop.assert_awaited_once()

    def test_jog_stop_agent_not_started_503(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui))
        client = TestClient(app)
        resp = client.post("/api/debug/arm/jog_stop")
        assert resp.status_code == 503


class TestArmControl:
    """POST /speed /goto /save /home /grip /release /light：透传 RobotService。"""

    def test_speed_calls_set_speed(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/speed", json={"v": 0.08})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.set_speed.assert_awaited_once_with(0.08)

    def test_goto_calls_goto_waypoint(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/goto", json={"name": "home"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.goto_waypoint.assert_awaited_once_with("home")

    def test_goto_unknown_waypoint_400(self):
        client, gui = _make_client()
        gui._orchestrator.ctx.robot.goto_waypoint = AsyncMock(side_effect=KeyError("点位 foo 不存在"))
        resp = client.post("/api/debug/arm/goto", json={"name": "foo"})
        assert resp.status_code == 400

    def test_save_reads_pose_and_sets_waypoint(self):
        wp = MagicMock()
        client, gui = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), waypoints=wp)
        resp = client.post("/api/debug/arm/save", json={"name": "test_wp"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.get_pose.assert_awaited_once()
        wp.set.assert_called_once()
        assert wp.set.call_args.args[0] == "test_wp"
        assert wp.set.call_args.args[1].x == pytest.approx(0.3)

    def test_home_calls_go_home(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/home")
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.go_home.assert_awaited_once()

    def test_grip_calls_grip(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/grip")
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.grip.assert_awaited_once()

    def test_release_calls_release(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/release")
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.release.assert_awaited_once()

    def test_light_on_calls_light_true(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/light", json={"on": True})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.light.assert_awaited_once_with(True)

    def test_light_off_calls_light_false(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/arm/light", json={"on": False})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.light.assert_awaited_once_with(False)


class TestArmStatus:
    """GET /api/debug/arm/status：连接状态。"""

    def test_status_returns_connected(self):
        client, _ = _make_client(connected=True)
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 200
        assert resp.json()["connected"] is True

    def test_status_returns_disconnected(self):
        client, _ = _make_client(connected=False)
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 200
        assert resp.json()["connected"] is False

    def test_status_503_when_agent_not_started(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui))
        client = TestClient(app)
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 503


class TestArmLimits:
    """GET/POST /api/debug/arm/limits：软限幅阈值运行时可调。"""

    def test_get_limits_returns_defaults(self):
        client, _ = _make_client()
        resp = client.get("/api/debug/arm/limits")
        assert resp.status_code == 200
        data = resp.json()
        assert data["xy_radius_m"] == pytest.approx(0.85)
        assert data["z_lower_m"] == pytest.approx(0.0)

    def test_set_limits_persists_and_affects_jog(self):
        client, gui = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        # 放宽半径到 0.95：0.84+0.05=0.89 不再越界
        resp = client.post("/api/debug/arm/limits", json={"xy_radius_m": 0.95})
        assert resp.status_code == 200
        assert resp.json()["xy_radius_m"] == pytest.approx(0.95)
        # jog X+ 50mm（默认半径下会越界），放宽后应通过
        gui._orchestrator.ctx.robot.get_pose = AsyncMock(return_value=RobotPose(x=0.84, y=0.0, z=0.15, qw=1.0))
        resp2 = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 50})
        assert resp2.status_code == 200
        gui._orchestrator.ctx.robot.move_rel.assert_awaited_once()


class TestArmErrors:
    """通信异常 -> 502。"""

    def test_pose_connection_error_502(self):
        client, gui = _make_client()
        gui._orchestrator.ctx.robot.get_pose = AsyncMock(side_effect=ConnectionError("机械臂掉线"))
        resp = client.get("/api/debug/arm/pose")
        assert resp.status_code == 502

    def test_jog_move_rel_connection_error_502(self):
        client, gui = _make_client()
        gui._orchestrator.ctx.robot.get_pose = AsyncMock(return_value=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        gui._orchestrator.ctx.robot.move_rel = AsyncMock(side_effect=ConnectionError("掉线"))
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 502
