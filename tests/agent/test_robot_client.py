"""RobotClient 测试（使用 aubo_smoke_server 冒烟服务端，真实 TCP 环路）。

覆盖：命令→OK、ERROR 响应抛 RobotCommandError、GETPOSE 解析、
client 模式锁内惰性重连（断线后下条命令自动重连，不双重连接）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from aubo_smoke_server.server import start_tcp_server
from aubo_smoke_server.state import ArmState

from embodied_agent.robot.client import RobotClient, RobotCommandError
from embodied_agent.robot.pose import RobotPose


@pytest_asyncio.fixture()
async def smoke():
    """启动冒烟服务端（ephemeral port），yield (state, port)。"""
    state = ArmState()
    server = await start_tcp_server(state, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield state, port
    server.close()


class TestCommandResponse:
    @pytest.mark.asyncio
    async def test_ok_command(self, smoke):
        _, port = smoke
        client = RobotClient("127.0.0.1", port, mode="client")
        await client.establish()
        assert await client.go_home() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_error_response_raises(self, smoke):
        """冒烟服务回 ERROR,IK_FAIL → 抛 RobotCommandError。"""
        state, port = smoke
        state.error_cmd = "MOVEJ"
        client = RobotClient("127.0.0.1", port, mode="client")
        await client.establish()
        with pytest.raises(RobotCommandError, match="INJECTED"):
            await client.movej(RobotPose())
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_get_pose(self, smoke):
        _, port = smoke
        client = RobotClient("127.0.0.1", port, mode="client")
        await client.establish()
        pose = await client.get_pose()
        assert pose.x == pytest.approx(0.3)
        assert pose.y == pytest.approx(-0.2)
        assert pose.qw == pytest.approx(1.0)
        await client.disconnect()


class TestLazyReconnect:
    @pytest.mark.asyncio
    async def test_reconnects_after_server_restart(self):
        """先连失败 → 服务起来后下条命令锁内重连成功。"""
        state = ArmState()

        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0, mode="client")
        with pytest.raises(ConnectionError):
            await client.go_home()

        server = await start_tcp_server(state, "127.0.0.1", port)
        try:
            assert await client.go_home() is True
            assert state.connection_count == 1
        finally:
            await client.disconnect()
            server.close()

    @pytest.mark.asyncio
    async def test_establish_soft_fail_then_lazy_reconnect(self):
        """establish 软失败：首连失败返回 False 不抛，服务起来后下条命令锁内惰性重连。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0, mode="client")
        assert await client.establish() is False
        assert client.is_connected is False

        state = ArmState()
        server = await start_tcp_server(state, "127.0.0.1", port)
        try:
            assert await client.go_home() is True
            assert client.is_connected
        finally:
            await client.disconnect()
            server.close()

    @pytest.mark.asyncio
    async def test_establish_returns_true_when_connected(self, smoke):
        _, port = smoke
        client = RobotClient("127.0.0.1", port, timeout=1.0, mode="client")
        assert await client.establish() is True
        assert client.is_connected
        await client.disconnect()


class TestProbe:
    @pytest.mark.asyncio
    async def test_probe_alive(self, smoke):
        """GETPOSE 真实往返 → True（独立短连接，不建立/影响业务连接）。"""
        _, port = smoke
        client = RobotClient("127.0.0.1", port, mode="client")
        assert await client.probe() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_does_not_touch_business_connection(self, smoke):
        """独立短连接探活：业务命令锁被占用时 probe 仍能完成（卡顿根因回归测试）。"""
        _, port = smoke
        client = RobotClient("127.0.0.1", port, mode="client")
        async with client._cmd_lock:  # 模拟业务命令长时间持锁
            assert await asyncio.wait_for(client.probe(), timeout=5) is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_unreachable(self):
        """连不上 → False（不抛异常）。"""
        client = RobotClient("127.0.0.1", 1, timeout=0.5, mode="client")
        assert await client.probe() is False

    @pytest.mark.asyncio
    async def test_probe_error_response(self, smoke):
        """服务回 ERROR → False（服务异常也算探活失败）。"""
        state, port = smoke
        state.error_cmd = "GETPOSE"
        client = RobotClient("127.0.0.1", port, mode="client")
        assert await client.probe() is False
        await client.disconnect()


class TestShieldCancelSemantics:
    """验证 _send_command 的 shield/lock 语义。"""

    @pytest.mark.asyncio
    async def test_cancel_inflight_transaction_still_completes(self, smoke):
        """外层协程被取消时，shield 保护的事务仍把响应从 socket 读完。"""
        state, port = smoke
        state.latency = 0.3
        client = RobotClient("127.0.0.1", port, timeout=5.0, mode="client")
        await client.establish()

        task = asyncio.create_task(client.go_home())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await asyncio.sleep(0.4)

        state.latency = 0.0
        assert await client.go_home() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_stop_after_cancel_works(self, smoke):
        """取消后发送 STOP：锁在事务完成后才释放，STOP 不会与残留事务并发 readline。"""
        state, port = smoke
        state.latency = 0.3
        client = RobotClient("127.0.0.1", port, timeout=5.0, mode="client")
        await client.establish()

        task = asyncio.create_task(client.movej(RobotPose(x=0.1, y=0.2, z=0.3)))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await asyncio.sleep(0.4)

        state.latency = 0.0
        assert await client.stop() is True
        await client.disconnect()
