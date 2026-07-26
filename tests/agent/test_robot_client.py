"""RobotClient 测试（伪 Lua 服务端，真实 TCP 环路）。

覆盖：命令→OK、ERROR 响应抛 RobotCommandError、GETPOSE 解析、
client 模式锁内惰性重连（断线后下条命令自动重连，不双重连接）。
"""

from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

from embodied_agent.robot.client import RobotClient, RobotCommandError
from embodied_agent.robot.pose import RobotPose


class FakeLuaServer:
    """模拟 robot_tcp_server.aubo：按命令表回应，ERROR 可注入。"""

    def __init__(self):
        self.server: asyncio.AbstractServer | None = None
        self.connections = 0
        self.error_response: str | None = None  # 设置后所有命令回该错误
        self.response_delay: float = 0.0  # 响应前延迟（秒），模拟慢命令
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._on_conn, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server:
            self.server.close()
            # Python 3.12+ 的 wait_closed 会等活跃连接关闭，先主动断开所有连接
            for writer in self._writers:
                writer.close()
            await self.server.wait_closed()

    async def _on_conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.connections += 1
        self._writers.add(writer)
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode().strip()
                if self.response_delay > 0:
                    await asyncio.sleep(self.response_delay)
                if self.error_response is not None:
                    writer.write((self.error_response + "\n").encode())
                elif cmd == "GETPOSE":
                    writer.write(b"POSE,0.300000,-0.200000,0.150000,1.000000,0.000000,0.000000,0.000000\n")
                else:
                    writer.write(b"OK\n")
                await writer.drain()
        except (OSError, ConnectionError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()


@pytest_asyncio.fixture()
async def lua():
    server = FakeLuaServer()
    port = await server.start()
    yield server, port
    await server.stop()


class TestCommandResponse:
    @pytest.mark.asyncio
    async def test_ok_command(self, lua):
        _, port = lua
        client = RobotClient("127.0.0.1", port, mode="client")
        await client.establish()
        assert await client.go_home() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_error_response_raises(self, lua):
        """Lua 回 ERROR,IK_FAIL → 抛 RobotCommandError（不再静默 False）。"""
        server, port = lua
        server.error_response = "ERROR,IK_FAIL"
        client = RobotClient("127.0.0.1", port, mode="client")
        await client.establish()
        with pytest.raises(RobotCommandError, match="IK_FAIL"):
            await client.movej(RobotPose())
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_get_pose(self, lua):
        _, port = lua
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
        server = FakeLuaServer()

        # 先探一个空闲端口再释放，确保 client 首次连不上
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0, mode="client")
        with pytest.raises(ConnectionError):
            await client.go_home()  # 服务未起 → 连接失败

        server.server = await asyncio.start_server(server._on_conn, "127.0.0.1", port)
        try:
            assert await client.go_home() is True  # 惰性重连成功
            assert server.connections == 1  # 只建了一个连接（锁内，无双重连接）
        finally:
            await server.stop()
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_establish_soft_fail_then_lazy_reconnect(self):
        """establish 软失败（与 VmClient.connect 一致）：首连失败返回 False 不抛，
        服务起来后下条命令锁内惰性重连。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0, mode="client")
        assert await client.establish() is False  # 不抛异常
        assert client.is_connected is False

        server = FakeLuaServer()
        server.server = await asyncio.start_server(server._on_conn, "127.0.0.1", port)
        try:
            assert await client.go_home() is True  # 使用时自动重连
            assert client.is_connected
        finally:
            await server.stop()
            await client.disconnect()

    @pytest.mark.asyncio
    async def test_establish_returns_true_when_connected(self, lua):
        _, port = lua
        client = RobotClient("127.0.0.1", port, timeout=1.0, mode="client")
        assert await client.establish() is True
        assert client.is_connected
        await client.disconnect()


class TestProbe:
    @pytest.mark.asyncio
    async def test_probe_alive(self, lua):
        """GETPOSE 真实往返 → True。"""
        _, port = lua
        client = RobotClient("127.0.0.1", port, mode="client")
        assert await client.probe() is True  # 未连接时先惰性重连
        assert client.is_connected
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_unreachable(self):
        """连不上 → False（不抛异常）。"""
        client = RobotClient("127.0.0.1", 1, timeout=0.5, mode="client")
        assert await client.probe() is False

    @pytest.mark.asyncio
    async def test_probe_error_response(self, lua):
        """服务回 ERROR → False（服务异常也算探活失败）。"""
        server, port = lua
        server.error_response = "ERROR,IK_FAIL"
        client = RobotClient("127.0.0.1", port, mode="client")
        assert await client.probe() is False
        await client.disconnect()


class TestShieldCancelSemantics:
    """验证 _send_command 的 shield/lock 语义：
    外层取消时底层事务仍完成（响应被正确消费），锁持有到事务结束，
    后续命令看到干净的 socket 流。
    """

    @pytest.mark.asyncio
    async def test_cancel_inflight_transaction_still_completes(self, lua):
        """外层协程被取消时，shield 保护的事务仍把响应从 socket 读完，
        下一条命令不会看到上一条的残留响应（流不错位）。"""
        server, port = lua
        server.response_delay = 0.3  # 慢响应，给取消留时间窗口
        client = RobotClient("127.0.0.1", port, timeout=5.0, mode="client")
        await client.establish()

        # 发起一条慢命令，在响应到达前取消外层协程
        task = asyncio.create_task(client.go_home())
        await asyncio.sleep(0.05)  # 确保命令已发出、正在等响应
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # 等 shield 内事务完成（响应被消费），给足时间
        await asyncio.sleep(0.4)

        # 取消延迟，后续命令正常响应
        server.response_delay = 0.0
        # 如果流错位，这里会收到上一条的残留 "OK" 或超时
        assert await client.go_home() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_stop_after_cancel_works(self, lua):
        """取消后发送 STOP：锁在事务完成后才释放，STOP 不会与残留事务并发 readline。"""
        server, port = lua
        server.response_delay = 0.3
        client = RobotClient("127.0.0.1", port, timeout=5.0, mode="client")
        await client.establish()

        # 发起慢命令并取消
        task = asyncio.create_task(client.movej(RobotPose(x=0.1, y=0.2, z=0.3)))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # 等 shield 内事务完成
        await asyncio.sleep(0.4)

        # STOP 应正常工作（锁已释放、流干净）
        server.response_delay = 0.0
        assert await client.stop() is True
        await client.disconnect()
