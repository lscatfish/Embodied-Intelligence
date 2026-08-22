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

from embodied_agent.config import AppConfig
from embodied_agent.debug.router import create_debug_router
from embodied_agent.robot.motion_hub import MotionControlHub
from embodied_agent.robot.waypoint import HOME
from robot_protocol.pose import RobotPose


def _make_client(*, connected=True, pose=None, waypoints=None, hub=None):
    """构造 TestClient + mock gui + 真实 config（save 打桩不写 .env）。pose 默认一个安全位姿。

    hub：真实 MotionControlHub。缺省构造已激活 debug 的 hub（显式激活语义下
    写端点可用的常规态）；激活闸三态用例自建 hub 注入。
    """
    if hub is None:
        hub = MotionControlHub()
        hub.activate("debug")
    gui = MagicMock()
    gui.motion_hub = hub
    gui._orchestrator = MagicMock()
    ctx = gui._orchestrator.ctx
    robot = ctx.robot
    robot.is_connected = connected
    robot.probe = AsyncMock(return_value=connected)
    robot.get_pose = AsyncMock(return_value=pose or RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    robot.move_rel = AsyncMock(return_value=True)
    robot.rotate_rel = AsyncMock(return_value=True)
    robot.move_to = AsyncMock(return_value=True)
    robot.move_line_to = AsyncMock(return_value=True)
    robot.goto_waypoint = AsyncMock(return_value=True)
    robot.go_home = AsyncMock(return_value=True)
    robot.grip = AsyncMock(return_value=True)
    robot.release = AsyncMock(return_value=True)
    robot.light = AsyncMock(return_value=True)
    manual = MagicMock()

    async def move_relative(*args):
        return await robot.move_rel(*args)

    async def rotate_relative(*args):
        return await robot.rotate_rel(*args)

    async def move_joint(*args):
        return await robot.move_to(*args)

    async def move_linear(*args):
        return await robot.move_line_to(*args)

    async def goto_named(*args):
        return await robot.goto_waypoint(*args)

    manual.move_relative = AsyncMock(side_effect=move_relative)
    manual.rotate_relative = AsyncMock(side_effect=rotate_relative)
    manual.move_joint = AsyncMock(side_effect=move_joint)
    manual.move_linear = AsyncMock(side_effect=move_linear)
    manual.goto_named = AsyncMock(side_effect=goto_named)
    recovery = MagicMock()

    async def manual_home():
        return await robot.go_home()

    recovery.manual_home = AsyncMock(side_effect=manual_home)
    ctx.motion.manual = AsyncMock(return_value=manual)
    ctx.motion.recovery = AsyncMock(return_value=recovery)
    gui.waypoints = waypoints if waypoints is not None else MagicMock()
    config = AppConfig(_env_file=None)
    # 实例级 save 打桩（绕开 pydantic __setattr__ 限制）：POST /limits 不落盘
    object.__setattr__(config, "save", MagicMock())
    # 真实配置管家（热应用目标全 mock；z_lower_m 是读 live 字段不会触碰它们）
    from embodied_agent.config_committer import ConfigCommitter

    committer = ConfigCommitter(
        config,
        env_path="unused.env",
        appliers={"ai": AsyncMock(), "speech": AsyncMock(), "vision": AsyncMock(), "robot": AsyncMock()},
    )
    gui.commit_config = committer.commit
    app = FastAPI()
    app.include_router(create_debug_router(gui, config))
    return TestClient(app), gui, config


class TestArmPose:
    """GET /api/debug/arm/pose：返回位姿（米 + 四元数 + RPY 度）。"""

    def test_pose_returns_fields_in_meters_and_degrees(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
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
        # 高频轮询静默语义（issue #424 合并 read_pose）：get_pose(logged=False)
        gui._orchestrator.ctx.robot.get_pose.assert_awaited_once_with(logged=False)

    def test_pose_agent_not_started_503(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui, AppConfig(_env_file=None)))
        client = TestClient(app)
        resp = client.get("/api/debug/arm/pose")
        assert resp.status_code == 503


class TestArmJog:
    """POST /api/debug/arm/jog：点按一步（含软限幅）。step 平移轴=mm，旋转轴=度。"""

    def test_jog_translate_x_calls_move_rel_in_meters(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        robot = gui._orchestrator.ctx.robot
        robot.move_rel.assert_awaited_once()
        assert robot.move_rel.call_args.args == pytest.approx([0.01, 0.0, 0.0])  # 10mm -> 0.01m

    def test_jog_rotate_roll_calls_rotate_rel_in_radians(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "roll", "dir": 1, "step": 5})
        assert resp.status_code == 200
        robot = gui._orchestrator.ctx.robot
        robot.rotate_rel.assert_awaited_once()
        args = robot.rotate_rel.call_args.args
        assert args[0] == pytest.approx(math.radians(5))  # 5度 -> 弧度
        assert args[1] == pytest.approx(0.0)
        assert args[2] == pytest.approx(0.0)

    def test_jog_negative_dir_y(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/jog", json={"axis": "y", "dir": -1, "step": 20})
        assert resp.status_code == 200
        assert gui._orchestrator.ctx.robot.move_rel.call_args.args == pytest.approx([0.0, -0.02, 0.0])

    def test_jog_soft_limit_rejection_maps_to_400(self):
        """软限幅校验收口在 RobotService：service 抛 ValueError → 端点转 400。"""
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.move_rel = AsyncMock(side_effect=ValueError("越界：Z -0.010 低于下限 0.0m"))
        resp = client.post("/api/debug/arm/jog", json={"axis": "z", "dir": -1, "step": 20})
        assert resp.status_code == 400
        assert "低于下限" in resp.json()["detail"]

    def test_jog_rotate_not_soft_limited(self):
        # 旋转轴不限位姿软限幅，正常调用 rotate_rel
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "yaw", "dir": -1, "step": 30})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.rotate_rel.assert_awaited_once()

    def test_jog_invalid_axis_400(self):
        client, _, _ = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "foo", "dir": 1, "step": 10})
        assert resp.status_code == 400

    def test_jog_invalid_dir_400(self):
        client, _, _ = _make_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 2, "step": 10})
        assert resp.status_code == 400


class TestArmControl:
    """POST /goto /save /home /grip /release /light：透传 RobotService。"""

    def test_goto_calls_goto_waypoint(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/goto", json={"name": HOME})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.goto_waypoint.assert_awaited_once_with(HOME)

    def test_goto_unknown_waypoint_400(self):
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.goto_waypoint = AsyncMock(side_effect=KeyError("点位 foo 不存在"))
        resp = client.post("/api/debug/arm/goto", json={"name": "foo"})
        assert resp.status_code == 400

    def test_save_reads_pose_and_sets_waypoint(self):
        wp = MagicMock()
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), waypoints=wp)
        resp = client.post("/api/debug/arm/save", json={"name": "test_wp"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.get_pose.assert_awaited_once()
        wp.set.assert_called_once()
        assert wp.set.call_args.args[0] == "test_wp"
        assert wp.set.call_args.args[1].x == pytest.approx(0.3)

    def test_home_calls_go_home(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/home")
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.go_home.assert_awaited_once()

    def test_grip_calls_grip(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/grip")
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.grip.assert_awaited_once()

    def test_release_calls_release(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/release")
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.release.assert_awaited_once()

    def test_light_on_calls_light_true(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/light", json={"on": True})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.light.assert_awaited_once_with(True)

    def test_light_off_calls_light_false(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/light", json={"on": False})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.light.assert_awaited_once_with(False)


class TestArmStatus:
    """GET /api/debug/arm/status：连接状态。"""

    def test_status_returns_connected(self):
        client, _, _ = _make_client(connected=True)
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 200
        assert resp.json()["connected"] is True

    def test_status_returns_disconnected(self):
        client, _, _ = _make_client(connected=False)
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 200
        assert resp.json()["connected"] is False

    def test_status_503_when_agent_not_started(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui, AppConfig(_env_file=None)))
        client = TestClient(app)
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 503


class TestArmLimits:
    """GET/POST /api/debug/arm/limits：读写 AppConfig 的 z_lower_m（持久化到 .env）。"""

    def test_get_limits_reflects_config(self):
        client, _, config = _make_client()
        resp = client.get("/api/debug/arm/limits")
        assert resp.status_code == 200
        data = resp.json()
        assert data["z_lower_m"] == pytest.approx(config.z_lower_m)
        assert "xy_radius_m" not in data

    def test_set_limits_z_lower_updates_config_and_persists(self):
        """POST 更新 z_lower_m 写入 config 并触发 save（落 .env），响应回当前值、无 warnings。"""
        client, _, config = _make_client()
        resp = client.post("/api/debug/arm/limits", json={"z_lower_m": 0.02})
        assert resp.status_code == 200
        assert resp.json()["z_lower_m"] == pytest.approx(0.02)
        assert "warnings" not in resp.json()
        assert config.z_lower_m == pytest.approx(0.02)
        config.save.assert_called_once()


class TestArmErrors:
    """通信异常 -> 502。"""

    def test_pose_connection_error_502(self):
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.get_pose = AsyncMock(side_effect=ConnectionError("机械臂掉线"))
        resp = client.get("/api/debug/arm/pose")
        assert resp.status_code == 502

    def test_jog_move_rel_connection_error_502(self):
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.get_pose = AsyncMock(return_value=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        gui._orchestrator.ctx.robot.move_rel = AsyncMock(side_effect=ConnectionError("掉线"))
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 502


class TestArmGotoPose:
    """POST /api/debug/arm/goto_pose：按绝对 XYZ(mm) + RPY(度) 直接到位。

    默认 movej（move_to），linear=True 走 movel（move_line_to）；软限幅预检越界 400。
    """

    def test_goto_pose_movej_calls_move_to_with_robotpose(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/goto_pose", json={"x": 300, "y": -200, "z": 150, "rx": 0, "ry": 0, "rz": 0})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["linear"] is False
        robot = gui._orchestrator.ctx.robot
        robot.move_to.assert_awaited_once()
        robot.move_line_to.assert_not_awaited()
        pose = robot.move_to.call_args.args[0]
        assert pose.x == pytest.approx(0.3)  # mm -> m
        assert pose.y == pytest.approx(-0.2)
        assert pose.z == pytest.approx(0.15)
        # rx=ry=rz=0 -> 单位四元数 (1,0,0,0)
        assert pose.qw == pytest.approx(1.0)
        assert pose.qx == pytest.approx(0.0)
        assert pose.qy == pytest.approx(0.0)
        assert pose.qz == pytest.approx(0.0)

    def test_goto_pose_linear_calls_move_line_to(self):
        client, gui, _ = _make_client()
        resp = client.post(
            "/api/debug/arm/goto_pose", json={"x": 300, "y": -200, "z": 150, "rx": 0, "ry": 0, "rz": 0, "linear": True}
        )
        assert resp.status_code == 200
        assert resp.json()["linear"] is True
        robot = gui._orchestrator.ctx.robot
        robot.move_line_to.assert_awaited_once()
        robot.move_to.assert_not_awaited()

    def test_goto_pose_rpy_to_quaternion(self):
        # rz=90° -> yaw=π/2 -> 四元数 qw=cos45° qz=sin45°（Z-Y-X）
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/goto_pose", json={"x": 300, "y": 0, "z": 150, "rx": 0, "ry": 0, "rz": 90})
        assert resp.status_code == 200
        pose = gui._orchestrator.ctx.robot.move_to.call_args.args[0]
        assert pose.qw == pytest.approx(math.cos(math.radians(45)), abs=1e-6)
        assert pose.qz == pytest.approx(math.sin(math.radians(45)), abs=1e-6)
        assert pose.qx == pytest.approx(0.0, abs=1e-9)
        assert pose.qy == pytest.approx(0.0, abs=1e-9)

    def test_goto_pose_soft_limit_z_rejected(self):
        """service 抛越界 ValueError → 400（收口在 RobotService.move_to）。"""
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.move_to = AsyncMock(side_effect=ValueError("越界：Z -0.010 低于下限 0.0m"))
        resp = client.post("/api/debug/arm/goto_pose", json={"x": 300, "y": 0, "z": -10, "rx": 0, "ry": 0, "rz": 0})
        assert resp.status_code == 400
        assert "低于下限" in resp.json()["detail"]

    def test_goto_pose_returns_pose_in_response(self):
        client, _, _ = _make_client()
        resp = client.post("/api/debug/arm/goto_pose", json={"x": 300, "y": -200, "z": 150, "rx": 0, "ry": 0, "rz": 0})
        data = resp.json()
        assert data["pose"]["x"] == pytest.approx(0.3)
        assert data["pose"]["y"] == pytest.approx(-0.2)
        assert data["pose"]["z"] == pytest.approx(0.15)

    def test_goto_pose_connection_error_502(self):
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.move_to = AsyncMock(side_effect=ConnectionError("掉线"))
        resp = client.post("/api/debug/arm/goto_pose", json={"x": 300, "y": 0, "z": 150, "rx": 0, "ry": 0, "rz": 0})
        assert resp.status_code == 502

    def test_goto_pose_agent_not_started_503(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui, AppConfig(_env_file=None)))
        client = TestClient(app)
        resp = client.post("/api/debug/arm/goto_pose", json={"x": 300, "y": 0, "z": 150, "rx": 0, "ry": 0, "rz": 0})
        assert resp.status_code == 503


class TestArmCommand:
    """POST /api/debug/arm/command：命令终端分发到 RobotService 方法（对标冒烟服务 13 条）。"""

    def test_command_home_returns_unknown(self):
        """HOME 命令已下线：命令终端返回 ERROR,UNKNOWN_CMD,HOME，不调 go_home。"""
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "HOME"})
        assert resp.status_code == 200
        assert resp.json()["response"] == "ERROR,UNKNOWN_CMD,HOME"
        gui._orchestrator.ctx.robot.go_home.assert_not_awaited()

    def test_command_grip_calls_grip(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "GRIP"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.grip.assert_awaited_once()

    def test_command_release_calls_release(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "RELEASE"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.release.assert_awaited_once()

    def test_command_light_on_calls_light_true(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "LIGHT_ON"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.light.assert_awaited_once_with(True)

    def test_command_light_off_calls_light_false(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "LIGHT_OFF"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.light.assert_awaited_once_with(False)

    def test_command_movej_calls_move_to(self):
        # MOVEJ x,y,z,qw,qx,qy,qz（米 + 四元数）
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "MOVEJ,0.3,-0.2,0.15,1,0,0,0"})
        assert resp.status_code == 200
        assert resp.json()["response"] == "OK"
        robot = gui._orchestrator.ctx.robot
        robot.move_to.assert_awaited_once()
        pose = robot.move_to.call_args.args[0]
        assert pose.x == pytest.approx(0.3)
        assert pose.qw == pytest.approx(1.0)

    def test_command_movel_calls_move_line_to(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "MOVEL,0.3,0,0.15,1,0,0,0"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.move_line_to.assert_awaited_once()

    def test_command_move_rel_calls_move_rel(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/command", json={"command": "MOVE_REL,0.01,0,0"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.move_rel.assert_awaited_once_with(0.01, 0.0, 0.0)

    def test_command_rotate_rel_calls_rotate_rel(self):
        # ROTATE_REL 弧度
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "ROTATE_REL,0.1,0,0"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.rotate_rel.assert_awaited_once_with(0.1, 0.0, 0.0)

    def test_command_descend_uses_move_rel(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/command", json={"command": "DESCEND,0.05"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.move_rel.assert_awaited_once_with(0.0, 0.0, -0.05)

    def test_command_ascend_uses_move_rel(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=0.0, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/command", json={"command": "ASCEND,0.05"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.move_rel.assert_awaited_once_with(0.0, 0.0, 0.05)

    def test_command_getpose_returns_pose_string(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
        resp = client.post("/api/debug/arm/command", json={"command": "GETPOSE"})
        assert resp.status_code == 200
        assert resp.json()["response"].startswith("POSE,")
        gui._orchestrator.ctx.robot.get_pose.assert_awaited_once()

    def test_command_unknown_returns_error_string(self):
        client, _, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "FOO,1,2"})
        assert resp.status_code == 200
        assert resp.json()["response"] == "ERROR,UNKNOWN_CMD,FOO"

    def test_command_case_insensitive(self):
        client, gui, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "grip"})
        assert resp.status_code == 200
        gui._orchestrator.ctx.robot.grip.assert_awaited_once()

    def test_command_movej_soft_limit_rejected(self):
        """service 抛越界 ValueError → 400。"""
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.move_to = AsyncMock(side_effect=ValueError("越界：Z -0.010 低于下限 0.0m"))
        resp = client.post("/api/debug/arm/command", json={"command": "MOVEJ,0.9,0,-0.01,1,0,0,0"})
        assert resp.status_code == 400
        assert "越界" in resp.json()["detail"]

    def test_command_move_rel_soft_limit_rejected(self):
        client, gui, _ = _make_client(pose=RobotPose(x=0.84, y=0.0, z=0.15, qw=1.0))
        gui._orchestrator.ctx.robot.move_rel = AsyncMock(side_effect=ValueError("越界：Z -0.010 低于下限 0.0m"))
        resp = client.post("/api/debug/arm/command", json={"command": "MOVE_REL,0,0,-0.2"})
        assert resp.status_code == 400
        assert "越界" in resp.json()["detail"]

    def test_command_bad_arg_count_400(self):
        client, _, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "MOVEJ,0.3,0,0.15,1,0,0"})
        assert resp.status_code == 400

    def test_command_non_numeric_args_400(self):
        client, _, _ = _make_client()
        resp = client.post("/api/debug/arm/command", json={"command": "MOVE_REL,0,0,abc"})
        assert resp.status_code == 400

    def test_command_connection_error_502(self):
        client, gui, _ = _make_client()
        gui._orchestrator.ctx.robot.grip = AsyncMock(side_effect=ConnectionError("掉线"))
        resp = client.post("/api/debug/arm/command", json={"command": "GRIP"})
        assert resp.status_code == 502

    def test_command_agent_not_started_503(self):
        gui = MagicMock()
        gui._orchestrator = None
        app = FastAPI()
        app.include_router(create_debug_router(gui, AppConfig(_env_file=None)))
        client = TestClient(app)
        resp = client.post("/api/debug/arm/command", json={"command": "GRIP"})
        assert resp.status_code == 503


class TestArmActivationGate:
    """写端点激活闸（issue #667 期 4a 显式激活语义）：只读/纯配置端点不受闸影响。

    debug 模块经 POST /api/motion/activate 显式激活后方可下发运动；未激活 409
    （报文含激活指引）、被他模块占用 409（报文含占用者 ID——面板三态经
    GET /api/motion/active 渲染，不再按请求临时租占）。写操作不释放激活——
    激活态由用户显式管理。
    """

    def _hub_client(self, *, activate_debug=True):
        """构造挂真实 hub 的 client；默认先显式激活 debug。"""
        hub = MotionControlHub()
        if activate_debug:
            hub.activate("debug")
        client, _, _ = _make_client(hub=hub)
        return client, hub

    def _busy_client(self, owner="homography"):
        """构造 hub 被标定会话（兼容面 acquire）占用的 client。"""
        hub = MotionControlHub()
        hub.acquire(owner)
        client, _, _ = _make_client(hub=hub)
        return client, owner

    def test_status_not_blocked_when_busy(self):
        client, _ = self._busy_client()
        resp = client.get("/api/debug/arm/status")
        assert resp.status_code == 200
        assert resp.json()["connected"] is True

    def test_pose_not_blocked_when_busy(self):
        client, _ = self._busy_client()
        resp = client.get("/api/debug/arm/pose")
        assert resp.status_code == 200

    def test_get_limits_not_blocked_when_busy(self):
        client, _ = self._busy_client()
        resp = client.get("/api/debug/arm/limits")
        assert resp.status_code == 200

    def test_jog_blocked_when_not_activated_409(self):
        """未显式激活：409 且报文提示未激活（不再静默租占）；detail 形态与统一端点一致。"""
        client, hub = self._hub_client(activate_debug=False)
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["active"] is None
        assert "尚未激活" in detail["message"]
        assert hub.active is None  # 闸不改变激活状态

    def test_jog_blocked_when_busy_409_reports_holder(self):
        client, owner = self._busy_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["active"] == owner
        assert f"被 {owner} 占用" in detail["message"]

    def test_jog_allowed_when_debug_activated(self):
        client, hub = self._hub_client()
        resp = client.post("/api/debug/arm/jog", json={"axis": "x", "dir": 1, "step": 10})
        assert resp.status_code == 200
        assert hub.active == "debug"  # 写操作不释放激活（显式管理语义）

    @pytest.mark.parametrize(
        ("path", "payload"),
        [
            ("/api/debug/arm/goto", {"name": HOME}),
            ("/api/debug/arm/save", {"name": "test_wp"}),
            ("/api/debug/arm/home", {}),
            ("/api/debug/arm/grip", {}),
            ("/api/debug/arm/release", {}),
            ("/api/debug/arm/light", {"on": True}),
            ("/api/debug/arm/goto_pose", {"x": 300, "y": 0, "z": 150, "rx": 0, "ry": 0, "rz": 0}),
            ("/api/debug/arm/command", {"command": "GRIP"}),
        ],
    )
    def test_write_endpoints_blocked_when_busy_409(self, path, payload):
        """除 /jog 外其余带闸写端点：hub 被外部占用时同样 409（逐端点验证闸已挂载）。"""
        client, owner = self._busy_client()
        resp = client.post(path, json=payload)
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == owner
        assert f"被 {owner} 占用" in resp.json()["detail"]["message"]

    def test_post_limits_not_blocked_when_busy(self):
        """POST /limits 是纯配置写、与机械臂状态无关，hub 被占用时不应被闸误伤。"""
        client, _ = self._busy_client()
        resp = client.post("/api/debug/arm/limits", json={"z_lower_m": 0.02})
        assert resp.status_code == 200
        assert resp.json()["z_lower_m"] == pytest.approx(0.02)
