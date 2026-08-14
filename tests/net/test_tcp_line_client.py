"""TcpLineClient 基类契约测试（asyncio 起真实 TCP 服务端，验证共性行为）。

覆盖：行事务一问一答、锁内惰性重连、模板探活（复用业务连接、2s 封顶、失败断开）。
"""

from __future__ import annotations

import asyncio
import time

import pytest
import pytest_asyncio

from embodied_agent.net.tcp_line_client import TcpLineClient


def _expire_cooldown(client: TcpLineClient) -> None:
    """拨回失败时刻越过冷却期（可拨时钟），替代真实 sleep 等冷却过期。

    只改测试侧已记录的失败时刻，不触碰超时/冷却语义本身（ADR 0016）。
    """
    assert client._connect_failed_at is not None  # 前置：已有一次真实失败进冷却
    client._connect_failed_at = time.monotonic() - client._CONNECT_COOLDOWN_S - 0.01


class _EchoLineClient(TcpLineClient):
    """最小实现：探活命令 PING，收到 PONG 判活。"""

    _DELIMITER = b"\n"

    def _probe_command(self) -> str:
        return "PING"

    def _probe_ok(self, resp: str) -> bool:
        return resp.strip() == "PONG"


async def _start_echo(responder, port: int = 0) -> tuple[asyncio.Server, int]:
    """起一个行回显服务端：每行交给 responder(line)->reply 处理。"""

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                reply = responder(line.decode("ascii").strip())
                if reply is not None:
                    writer.write((reply + "\n").encode("ascii"))
                    await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", port)
    return server, server.sockets[0].getsockname()[1]


async def _start_delayed_drop(delay_s: float) -> tuple[asyncio.Server, int, list[str]]:
    """起一个能建连但收到命令后延迟断开的故障服务端。"""

    commands: list[str] = []

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        line = await reader.readline()
        commands.append(line.decode("ascii").strip())
        await asyncio.sleep(delay_s)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1], commands


@pytest_asyncio.fixture()
async def echo_server():
    server, port = await _start_echo(lambda line: "PONG" if line == "PING" else f"ECHO:{line}")
    yield port
    server.close()


class TestTransactLine:
    @pytest.mark.asyncio
    async def test_transact_one_question_one_answer(self, echo_server):
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=2.0)
        async with client._cmd_lock:
            await client._open()
            reply = await client._transact_line("HELLO")
        assert reply.strip() == "ECHO:HELLO"
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_close_interrupts_hanging_transaction_and_prevents_reconnect(self):
        """终止关闭主动打断挂起读取，排队/后续命令不得在关停中重新建连。"""
        command_received = asyncio.Event()
        release_server = asyncio.Event()

        async def _hang(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            await reader.readline()
            command_received.set()
            await release_server.wait()
            writer.close()

        server = await asyncio.start_server(_hang, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = _EchoLineClient("127.0.0.1", port, timeout=30.0)
        await client._open()
        transaction = asyncio.create_task(client._send_locked("PING"))
        await asyncio.wait_for(command_received.wait(), timeout=1.0)

        try:
            await asyncio.wait_for(client.close(), timeout=0.5)
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(transaction, timeout=0.5)
            with pytest.raises(ConnectionError, match="已关闭"):
                await client._send_locked("PING")
        finally:
            release_server.set()
            server.close()
            await server.wait_closed()

    @pytest.mark.asyncio
    async def test_lazy_reconnect_inside_lock(self):
        """先连失败 → 服务起来后锁内惰性重连成功。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = _EchoLineClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()

        server, _ = await _start_echo(lambda line: "PONG", port)
        try:
            client._clear_cooldown()  # 上次失败进了冷却：本用例测惰性重连本身，显式放行
            await client._open()  # 服务起来后可建连
            assert client.is_connected
        finally:
            await client.disconnect()
            server.close()


class _FastCoolClient(_EchoLineClient):
    """短冷却测试客户端：0.3s 冷却，测试不等真实 5s。"""

    _CONNECT_COOLDOWN_S = 0.3


class TestConnectCooldown:
    """连接冷却回归（#148：Windows connect 21s 不可截断 × 无冷却 = 21s×队长的积压雪崩）。

    用 127.0.0.1 拒连端口（RST 毫秒级失败）触发冷却，验证行为而非等待真实超时。
    """

    @staticmethod
    async def _refused_port() -> int:
        """拿一个已关闭的端口（拒连：connect 毫秒级 RST 失败）。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()
        return port

    @pytest.mark.asyncio
    async def test_cooldown_fast_fails_without_real_connect(self):
        """connect 失败后冷却期内：_open 立即抛「冷却中」，不再真连。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()  # 真连一次，失败进冷却

        with pytest.raises(ConnectionError, match="冷却中"):
            await asyncio.wait_for(client._open(), timeout=0.2)  # 冷却期内快速失败（远快于真连）

    @pytest.mark.asyncio
    async def test_cooldown_expires_allows_real_retry(self):
        """冷却期过后：允许真连（报真实连接错误，不再是「冷却中」）。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()

        _expire_cooldown(client)  # 越过冷却
        with pytest.raises(ConnectionError) as exc_info:
            await client._open()
        assert "冷却中" not in str(exc_info.value)  # 真连被拒，非冷却拦截

    @pytest.mark.asyncio
    async def test_send_locked_fast_fails_during_cooldown(self):
        """锁外预检：冷却中 _send_locked 立即抛，不排队等锁（防积压雪崩的关键一道）。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()

        async with client._cmd_lock:  # 锁被占也不等：预检先于进锁
            with pytest.raises(ConnectionError, match="冷却中"):
                await asyncio.wait_for(client._send_locked("PING"), timeout=0.2)

    @pytest.mark.asyncio
    async def test_send_locked_fast_fails_while_connect_in_progress(self):
        """连接进行中：并发请求快速失败共享单飞结论，不各自真连。"""
        client = _FastCoolClient("127.0.0.1", 1, timeout=1.0)
        client._connect_in_progress = True  # 模拟另一请求正在真连
        with pytest.raises(ConnectionError, match="连接进行中"):
            await asyncio.wait_for(client._send_locked("PING"), timeout=0.2)

    @pytest.mark.asyncio
    async def test_communication_failure_opens_cooldown_for_queued_commands(self):
        """连接成功但命令后断开：首个失败打开冷却，已排队命令不得逐个重连。"""
        server, port, commands = await _start_delayed_drop(0.05)
        client = _FastCoolClient("127.0.0.1", port, timeout=0.2)
        await client._open()

        try:
            results = await asyncio.gather(
                *(client._send_locked("PING") for _ in range(8)),
                return_exceptions=True,
            )
        finally:
            await client.disconnect()
            server.close()
            await server.wait_closed()

        assert all(isinstance(result, ConnectionError) for result in results)
        assert commands == ["PING"]
        assert sum("冷却中" in str(result) for result in results) == 7

    @pytest.mark.asyncio
    async def test_success_clears_cooldown(self):
        """连接成功清冷却：失败后服务恢复，冷却期外重连成功，后续请求不再被拦。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()

        server, _ = await _start_echo(lambda line: "PONG", port)
        try:
            _expire_cooldown(client)  # 越过冷却
            await client._open()
            assert client.is_connected
            assert client._connect_failed_at is None  # 冷却已清
            assert client._connect_blocked_reason() is None
        finally:
            await client.disconnect()
            server.close()

    @pytest.mark.asyncio
    async def test_disconnect_clears_cooldown(self):
        """手动断开清冷却：disconnect 后允许立即重连（不背离线冷却）。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()
        await client.disconnect()
        assert client._connect_failed_at is None

    @pytest.mark.asyncio
    async def test_close_interrupts_connect_in_progress(self, monkeypatch):
        """终止关闭应取消正在进行的建连，不等待系统 TCP 超时。"""
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def _hanging_open_connection(*_args, **_kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        monkeypatch.setattr(asyncio, "open_connection", _hanging_open_connection)
        client = _FastCoolClient("192.0.2.1", 8888, timeout=30.0)
        opening = asyncio.create_task(client._open())
        await asyncio.wait_for(started.wait(), timeout=0.2)

        await asyncio.wait_for(client.close(), timeout=0.2)

        with pytest.raises(asyncio.CancelledError):
            await opening
        assert cancelled.is_set()
        assert client._connect_blocked_reason() == "客户端已关闭"


class TestProbeTemplate:
    @pytest.mark.asyncio
    async def test_probe_success_reuses_connection(self, echo_server):
        """探活复用业务连接：探活后 is_connected 为 True。"""
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=2.0)
        assert client.is_connected is False
        assert await client.probe() is True
        assert client.is_connected is True  # 探活建立并保留业务连接
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_offline_returns_false_capped(self):
        """离线 → False，且 2s 封顶（业务超时故意设长，验证探活自身封顶不堵业务）。"""
        client = _EchoLineClient("127.0.0.1", 1, timeout=30.0)
        assert await asyncio.wait_for(client.probe(), timeout=3.0) is False

    @pytest.mark.asyncio
    async def test_probe_wrong_response_is_false(self):
        """探活命令回执不符 _probe_ok → False。"""
        server, port = await _start_echo(lambda line: "NOT_PONG")
        try:
            client = _EchoLineClient("127.0.0.1", port, timeout=2.0)
            assert await client.probe() is False
            await client.disconnect()
        finally:
            server.close()

    @pytest.mark.asyncio
    async def test_probe_closes_suspect_connection_on_failure(self):
        """探活收发失败 → 断开业务连接（is_connected 反映真实状态，下次命令惰性重连）。"""
        holder: dict = {}

        async def _on_conn(reader, writer):
            holder["writer"] = writer
            try:
                await reader.read(1024)
            except (ConnectionError, OSError, asyncio.CancelledError):
                pass

        server = await asyncio.start_server(_on_conn, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = _EchoLineClient("127.0.0.1", port, timeout=0.5)
        assert await client._open() is None or client.is_connected

        holder["writer"].close()  # 对端死亡
        assert await client.probe() is False
        assert client.is_connected is False  # 可疑连接已断开

        await client.disconnect()
        server.close()

    @pytest.mark.asyncio
    async def test_probe_skips_when_business_lock_held(self, echo_server):
        """业务命令持锁期间探活：直接判活（连接在用），不抢锁、不发命令、不断连。

        回归 #95/#91：运动命令持 _cmd_lock 期间，探活若等锁会被 2s 封顶超时进而
        _close() 断连、打断运动。快速路径让探活在锁占用时立即返回 True。
        """
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=2.0)
        await client._open()
        assert client.is_connected is True

        async with client._cmd_lock:  # 模拟业务命令持锁
            # 探活必须立即返回 True，不等待锁、不触碰连接
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is True
            assert client.is_connected is True  # 未断连

        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_false_after_consecutive_failures_despite_lock(self):
        """重连风暴假绿回归：对端 TCP 能连上但连上即断、不响应命令（臂上 Lua 停摆）。

        高频轮询持续持锁且 writer 常在（刚重连上），旧捷径会常亮假绿；
        连续通信失败达阈值后探活必须无视锁状态判离线。
        """

        async def _drop(reader, writer):
            writer.close()

        server = await asyncio.start_server(_drop, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = _EchoLineClient("127.0.0.1", port, timeout=2.0)
        await client._open()  # TCP 建连成功（对端接受连接）
        assert client.is_connected is True

        for _ in range(2):  # 连续两次通信失败（对端连上即断）
            assert await client.probe() is False

        client._clear_cooldown()  # 本用例只测连续失败后的探活判定，显式越过新通信失败冷却
        await client._open()  # 再次重连成功：writer 存在（风暴现场）
        async with client._cmd_lock:
            assert client.is_connected is True
            assert await client.probe() is False  # 无修复时此处为 True（假绿）

        server.close()

    @pytest.mark.asyncio
    async def test_success_clears_failure_count_restores_lock_shortcut(self, echo_server):
        """任一事务成功清零连续失败计数，持锁捷径恢复原语义（不误伤长运动命令）。"""
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=2.0)
        client._consecutive_comm_failures = 2

        reply = await client._send_locked("PING")  # 业务事务成功 → 清零
        assert reply.strip() == "PONG"
        assert client._consecutive_comm_failures == 0

        async with client._cmd_lock:
            assert await client.probe() is True  # 恢复"持锁 + writer 在 = 在线"

        await client.disconnect()


class TestDeadlineCoversFullChain:
    """deadline 全链路（issue #322 行为要求 4）：排队、建连、写入、读取统一封顶。"""

    @pytest.mark.asyncio
    async def test_queued_command_fails_fast_by_own_deadline(self, echo_server):
        """锁被长事务占用时，排队命令按自身超时快速失败，不无限等锁。"""
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=5.0)
        await client._open()

        async with client._cmd_lock:  # 模拟长运动命令持锁
            started = asyncio.get_running_loop().time()
            with pytest.raises(ConnectionError, match="排队超时"):
                await client._send_locked("PING", timeout=0.2)
            elapsed = asyncio.get_running_loop().time() - started

        assert elapsed < 1.0  # 远小于持锁时长，deadline 覆盖排队段
        # 通道可能只是忙：排队超时不计入通信失败、不打开冷却
        assert client._consecutive_comm_failures == 0
        assert client._connect_failed_at is None
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_deadline_covers_write_and_read(self):
        """对端收命令后不响应：写+读整体按 deadline 封顶（不只封顶 readline）。"""

        handler_tasks: list[asyncio.Task] = []

        async def _silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            task = asyncio.current_task()
            assert task is not None  # handler 在任务中运行，current_task 必非 None
            handler_tasks.append(task)
            await reader.readline()
            await asyncio.sleep(30)

        server = await asyncio.start_server(_silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        client = _EchoLineClient("127.0.0.1", port, timeout=30.0)
        await client._open()
        try:
            started = asyncio.get_running_loop().time()
            with pytest.raises(ConnectionError):
                await client._send_locked("PING", timeout=0.3)
            assert asyncio.get_running_loop().time() - started < 1.0
        finally:
            await client.disconnect()
            server.close()
            # Python 3.12+ 的 wait_closed() 会等活跃 handler 结束；
            # handler 挂在 sleep(30) 模拟对端不响应，deadline 已断言，直接 cancel 避免白等 30s
            for task in handler_tasks:
                task.cancel()
            await server.wait_closed()


class TestConnectionStateMachine:
    """显式连接状态机（issue #322 设计方案 A）：COOLDOWN 过期后首次真连为 HALF_OPEN。"""

    @pytest.mark.asyncio
    async def test_states_through_failure_recovery_cycle(self, echo_server):
        """disconnected → connecting → ready；失败链路落 cooldown。"""
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=2.0)
        assert client.state == "disconnected"
        await client._open()
        assert client.state == "ready"
        await client.disconnect()
        assert client.state == "disconnected"

    @pytest.mark.asyncio
    async def test_half_open_probe_after_cooldown_expires(self, monkeypatch, wait_until):
        """冷却过期后的首次真连进入 half_open；终止关闭后可再建连（不背旧冷却）。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client._open()
        assert client.state == "cooldown"

        _expire_cooldown(client)  # 越过冷却
        hang = asyncio.Event()

        async def _hanging_open_connection(*_args, **_kwargs):
            await hang.wait()

        monkeypatch.setattr(asyncio, "open_connection", _hanging_open_connection)
        opening = asyncio.create_task(client._open())
        await wait_until(lambda: client.state == "half_open")  # 等真连任务进入半开探测

        await client.close()  # 终止关闭打断半开建连
        with pytest.raises(asyncio.CancelledError):
            await opening
