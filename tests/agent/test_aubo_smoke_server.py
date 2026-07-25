"""aubo_smoke_server ↔ RobotClient 集成测试（状态化位姿全链路，无需真机）。

覆盖：默认位姿、MOVEJ 状态更新、相对平移/升降、HOME 回原点、ERROR 注入、
未知命令与格式错误。
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.robot.client import RobotClient, RobotCommandError
from embodied_agent.robot.pose import RobotPose

_spec = importlib.util.spec_from_file_location(
    "aubo_smoke_main", Path(__file__).resolve().parents[2] / "tools" / "aubo_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)


class _ServerHandle:
    def __init__(self, server, thread):
        self.server = server
        self.thread = thread
        self.port = server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _start_server(**kwargs):
    server = smoke.AuboSmokeServer(("127.0.0.1", 0), smoke.ArmState(), **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return _ServerHandle(server, thread)


@pytest_asyncio.fixture()
async def robot_pair():
    handle = _start_server()
    client = RobotClient("127.0.0.1", handle.port, timeout=2.0, mode="client")
    await client.establish()
    yield client, handle
    await client.disconnect()
    handle.stop()


class TestStatefulPose:
    @pytest.mark.asyncio
    async def test_default_pose(self, robot_pair):
        client, _ = robot_pair
        pose = await client.get_pose()
        assert (pose.x, pose.y, pose.z, pose.qw) == pytest.approx((0.3, -0.2, 0.15, 1.0))

    @pytest.mark.asyncio
    async def test_movej_updates_pose(self, robot_pair):
        """MOVEJ 后 GETPOSE 返回新位姿（状态化，任务流程语义完整）。"""
        client, _ = robot_pair
        assert await client.movej(RobotPose(x=0.5, y=0.1, z=0.2)) is True
        pose = await client.get_pose()
        assert (pose.x, pose.y, pose.z) == pytest.approx((0.5, 0.1, 0.2))

    @pytest.mark.asyncio
    async def test_relative_moves_translate(self, robot_pair):
        client, _ = robot_pair
        await client.move_rel(0.01, -0.02, 0.03)
        await client.descend(0.05)
        pose = await client.get_pose()
        assert (pose.x, pose.y, pose.z) == pytest.approx((0.31, -0.22, 0.13))
        await client.ascend(0.05)
        assert (await client.get_pose()).z == pytest.approx(0.18)

    @pytest.mark.asyncio
    async def test_home_restores_start_pose(self, robot_pair):
        client, _ = robot_pair
        await client.movej(RobotPose(x=0.9, y=0.9, z=0.9))
        await client.go_home()
        pose = await client.get_pose()
        assert (pose.x, pose.y, pose.z) == pytest.approx((0.3, -0.2, 0.15))

    @pytest.mark.asyncio
    async def test_io_commands_ok(self, robot_pair):
        client, _ = robot_pair
        assert await client.grip() is True
        assert await client.release() is True
        assert await client.light_on() is True
        assert await client.light_off() is True
        assert await client.set_speed(0.1) is True
        assert await client.stop() is True


class TestErrorInjection:
    @pytest.mark.asyncio
    async def test_error_cmd_raises_robot_command_error(self):
        handle = _start_server(error_cmd="MOVEJ")
        client = RobotClient("127.0.0.1", handle.port, timeout=2.0, mode="client")
        await client.establish()
        with pytest.raises(RobotCommandError, match="INJECTED"):
            await client.movej(RobotPose())
        # 其他命令不受影响
        assert (await client.get_pose()).x == pytest.approx(0.3)
        await client.disconnect()
        handle.stop()


class TestCommandValidation:
    def test_unknown_command(self):
        state = smoke.ArmState()
        assert (
            smoke.handle_command(state, "FOO", latency=0, error_cmd=None, log=lambda m: None) == "ERROR,UNKNOWN_CMD,FOO"
        )

    def test_malformed_move(self):
        state = smoke.ArmState()
        assert (
            smoke.handle_command(state, "MOVEJ,1,2", latency=0, error_cmd=None, log=lambda m: None)
            == "ERROR,BAD_FORMAT,MOVEJ,1,2"
        )

    def test_empty_command(self):
        state = smoke.ArmState()
        assert smoke.handle_command(state, "", latency=0, error_cmd=None, log=lambda m: None) == "ERROR,EMPTY"

    def test_pose_parser(self):
        assert smoke._parse_pose("0.1,0.2,0.3") == (0.1, 0.2, 0.3, 1.0, 0.0, 0.0, 0.0)
        assert len(smoke._parse_pose("0.1,0.2,0.3,1,0,0,0")) == 7
        with pytest.raises(Exception, match="3 或 7 个分量"):
            smoke._parse_pose("0.1,0.2")
