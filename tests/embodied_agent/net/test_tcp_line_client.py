# SPDX-License-Identifier: Apache-2.0
"""TcpLineClient 基类契约测试（asyncio 起真实 TCP 服务端，验证共性行为）。

覆盖：send_command 一问一答、锁内惰性重连、模板探活（复用业务连接、2s 封顶、失败断开）。
断言只走公开接口（open/send_command/probe/state/is_connected/command_busy/connect_blocked_reason
/consecutive_comm_failures/重置冷却），锁占用用慢响应真实服务端让事务真实持锁，不读写私有状态。
"""

from __future__ import annotations

import asyncio
import contextlib

import pytest
import pytest_asyncio

from embodied_agent.net.tcp_line_client import TcpLineClient


class _FakeClock:
    """可拨时钟：注入 TcpLineClient.clock，测试直接推进时间越过冷却（不触碰私有状态）。"""

    def __init__(self, start: float = 0.0):
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


def _expire_cooldown(clock: _FakeClock) -> None:
    """推进时钟越过冷却期，替代真实 sleep 等冷却过期（ADR 0016）。"""
    clock.advance(60.0)  # 60s 远超任何测试冷却（0.3s 快速 / 5s 默认）


class _EchoLineClient(TcpLineClient):
    """最小实现：探活命令 PING，收到 PONG 判活。"""

    DELIMITER = b"\n"

    def probe_command(self) -> str:
        return "PING"

    def probe_ok(self, resp: str) -> bool:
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


async def _start_slow_echo(*, drop_first_connection: bool = False) -> tuple[asyncio.Server, int]:
    """慢回显服务端：普通命令即回（PING→PONG / ECHO）；HOLD 挂起 30s 不响应（让事务真实持锁）。

    drop_first_connection=True 时首连读一行即关（模拟对端连上即断假在线、臂上 Lua 停摆），
    后续连接正常回显——风暴场景单服务端复现「先连败积累、后恢复」。
    """
    conns = 0

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        nonlocal conns
        conns += 1
        try:
            if drop_first_connection and conns == 1:
                await reader.readline()  # 首连：读一行即关（对端连上即断）
                writer.close()
                return
            while True:
                line = await reader.readline()
                if not line:
                    break
                cmd = line.decode("ascii").strip()
                if cmd == "HOLD":
                    await asyncio.sleep(30)  # 挂起不发响应：命令锁被真实持有
                else:
                    reply = "PONG" if cmd == "PING" else f"ECHO:{cmd}"
                    writer.write((reply + "\n").encode("ascii"))
                    await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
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


class TestSendCommand:
    @pytest.mark.asyncio
    async def test_send_command_one_question_one_answer(self, echo_server):
        """send_command 一问一答：写一行（自动追加分隔符）+ 读一行（建连与串行化内部处理）。"""
        client = _EchoLineClient("127.0.0.1", echo_server, timeout=2.0)
        reply = await client.send_command("HELLO")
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
        await client.open()
        transaction = asyncio.create_task(client.send_command("PING"))
        await asyncio.wait_for(command_received.wait(), timeout=1.0)

        try:
            await asyncio.wait_for(client.close(), timeout=0.5)
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(transaction, timeout=0.5)
            with pytest.raises(ConnectionError, match="已关闭"):
                await client.send_command("PING")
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
            await client.open()

        server, _ = await _start_echo(lambda line: "PONG", port)
        try:
            client.reset_cooldown()  # 上次失败进了冷却：本用例测惰性重连本身，显式放行
            await client.open()  # 服务起来后可建连
            assert client.is_connected
        finally:
            await client.disconnect()
            server.close()


class _FastCoolClient(_EchoLineClient):
    """短冷却测试客户端：0.3s 冷却，测试不等真实 5s。"""

    def __init__(self, host: str, port: int, *, timeout: float = 1.0, **kwargs):
        super().__init__(host, port, timeout=timeout, cooldown_s=0.3, **kwargs)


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
        """connect 失败后冷却期内：open 立即抛「冷却中」，不再真连。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client.open()  # 真连一次，失败进冷却

        with pytest.raises(ConnectionError, match="冷却中"):
            await asyncio.wait_for(client.open(), timeout=0.2)  # 冷却期内快速失败（远快于真连）

    @pytest.mark.asyncio
    async def test_cooldown_expires_allows_real_retry(self):
        """冷却期过后：允许真连（报真实连接错误，不再是「冷却中」）。"""
        port = await self._refused_port()
        clock = _FakeClock()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0, clock=clock)
        with pytest.raises(ConnectionError):
            await client.open()

        _expire_cooldown(clock)  # 越过冷却
        with pytest.raises(ConnectionError) as exc_info:
            await client.open()
        assert "冷却中" not in str(exc_info.value)  # 真连被拒，非冷却拦截

    @pytest.mark.asyncio
    async def test_send_command_fast_fails_during_cooldown(self):
        """锁外预检：冷却中 send_command 立即抛「冷却中」，不排队等锁（防积压雪崩的关键一道）。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client.open()  # 真连失败进冷却

        # 0.2s wait_for 证明快速失败：不排队等锁、不真连（真连到拒连端口也毫秒级 RST，但冷却拦截更早）
        with pytest.raises(ConnectionError, match="冷却中"):
            await asyncio.wait_for(client.send_command("PING"), timeout=0.2)

    @pytest.mark.asyncio
    async def test_send_command_fast_fails_while_connect_in_progress(self, monkeypatch):
        """连接进行中：并发请求共享单飞结论，锁外预检先于进锁快速失败（不各自真连、不排队等锁）。

        首个 send_command 真实持锁并卡在建连（挂起 open_connection）——锁被持有且连接进行中；
        第二个 send_command 走入口 connect_blocked_reason() 预检立即抛「连接进行中」。
        若预检被删，第二个请求会阻塞在持锁上，wait_for(0.2) 抛 TimeoutError 而非 ConnectionError，
        由此钉住「预检先于进锁」的排序保证（#148 防 21s×队长积压雪崩的关键一道）。
        """
        started = asyncio.Event()

        async def _hanging_open_connection(*_args, **_kwargs):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(asyncio, "open_connection", _hanging_open_connection)
        client = _FastCoolClient("127.0.0.1", 1, timeout=1.0)
        first = asyncio.create_task(client.send_command("PING"))  # 首请求真实持锁 + 卡在建连
        await started.wait()
        try:
            assert client.command_busy is True  # 锁被真实持有（排队请求会卡在锁上）
            with pytest.raises(ConnectionError, match="连接进行中"):
                await asyncio.wait_for(client.send_command("PING"), timeout=0.2)
        finally:
            first.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await first
            await client.close()

    @pytest.mark.asyncio
    async def test_communication_failure_opens_cooldown_for_queued_commands(self):
        """连接成功但命令后断开：首个失败打开冷却，已排队命令不得逐个重连。"""
        server, port, commands = await _start_delayed_drop(0.05)
        client = _FastCoolClient("127.0.0.1", port, timeout=0.2)
        await client.open()

        try:
            results = await asyncio.gather(
                *(client.send_command("PING") for _ in range(8)),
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
        clock = _FakeClock()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0, clock=clock)
        with pytest.raises(ConnectionError):
            await client.open()

        server, _ = await _start_echo(lambda line: "PONG", port)
        try:
            _expire_cooldown(clock)  # 越过冷却
            await client.open()
            assert client.is_connected
            assert client.connect_blocked_reason() is None  # 冷却已清
        finally:
            await client.disconnect()
            server.close()

    @pytest.mark.asyncio
    async def test_disconnect_clears_cooldown(self):
        """手动断开清冷却：disconnect 后允许立即重连（不背离线冷却）。"""
        port = await self._refused_port()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client.open()
        await client.disconnect()
        assert client.connect_blocked_reason() is None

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
        opening = asyncio.create_task(client.open())
        await asyncio.wait_for(started.wait(), timeout=0.2)

        await asyncio.wait_for(client.close(), timeout=0.2)

        with pytest.raises(asyncio.CancelledError):
            await opening
        assert cancelled.is_set()
        assert client.connect_blocked_reason() == "客户端已关闭"


class TestExternalCancelOfConnect:
    """他方 _close() 取消在途建连（issue #1037）：CancelledError 不得逃逸业务调用方、不得落伪冷却。

    场景：业务命令（锁内惰性重连 / 直连 open）在建连在途时被 disconnect()/apply_config()/
    探活收尾的 _close() 取消。修复前 open() 的 CancelledError 分支一律 connect_failed() 落
    5s 冷却并把 CancelledError 原样抛给调用方——业务命令被误判「任务被停止」、新地址立即
    重连被「离线冷却中」拒绝。修复后按取消来源分流：他方失效转 ConnectionError 软失败、不落冷却。
    """

    @staticmethod
    async def _start_hanging_connect(monkeypatch) -> asyncio.Event:
        started = asyncio.Event()

        async def _hanging_open_connection(*_args, **_kwargs):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(asyncio, "open_connection", _hanging_open_connection)
        return started

    @pytest.mark.asyncio
    async def test_external_close_during_direct_connect_raises_connection_error(self, monkeypatch):
        """直连 open() 在途被 disconnect() 取消 → ConnectionError（非 CancelledError 逃逸）。

        覆盖 VmClient.connect/apply_config 直连路径：软失败语义要求 CancelledError 不得穿透。
        """
        started = await self._start_hanging_connect(monkeypatch)
        client = _FastCoolClient("192.0.2.1", 8888, timeout=5.0)
        opening = asyncio.create_task(client.open())
        await asyncio.wait_for(started.wait(), timeout=0.2)
        try:
            await client.disconnect()  # 他方 _close()（断开并允许立即重连）
            with pytest.raises(ConnectionError, match="连接已取消"):
                await asyncio.wait_for(opening, timeout=1.0)
            assert client.connect_blocked_reason() is None  # 无伪冷却，允许立即重连
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_external_close_during_lazy_reconnect_raises_connection_error(self, monkeypatch):
        """业务命令锁内惰性重连在途被断开 → send_command 抛 ConnectionError 而非 CancelledError。

        回归链2：修复前 CancelledError 穿透 send_command，编排层误判「任务被停止」导致状态悬挂。
        """
        started = await self._start_hanging_connect(monkeypatch)
        client = _FastCoolClient("192.0.2.1", 8888, timeout=5.0)
        cmd = asyncio.create_task(client.send_command("PING"))
        await asyncio.wait_for(started.wait(), timeout=0.2)  # 锁内惰性重连在途
        try:
            await client.disconnect()  # apply_config/disconnect 同款他方 _close()
            with pytest.raises(ConnectionError, match="连接已取消"):
                await asyncio.wait_for(cmd, timeout=1.0)
            assert client.connect_blocked_reason() is None
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_probe_close_during_direct_connect_no_pseudo_cooldown(self, monkeypatch):
        """探活预检快速失败收尾 _close() 取消直连建连在途 → 不落伪冷却（#1037 链1/链3）。

        apply_config 换地址直连建连在途（不持命令锁，故探活不走持锁捷径）时，看门狗探活
        预检「连接进行中」快速失败 → _close() 抢断该建连；修复前 open() 取消分支落 5s 伪冷却
        + CancelledError 逃逸（VmClient.connect 只捕 ConnectionError 会继续穿透），
        修复后转 ConnectionError 软失败、不落冷却、立即重连畅通。
        """
        started = await self._start_hanging_connect(monkeypatch)
        client = _FastCoolClient("192.0.2.1", 8888, timeout=5.0)
        opening = asyncio.create_task(client.open())  # 直连建连在途（apply_config.connect 同款）
        await asyncio.wait_for(started.wait(), timeout=0.2)
        try:
            assert await client.probe() is False  # 预检快速失败 → 收尾 _close() 取消在途建连
            with pytest.raises(ConnectionError, match="连接已取消"):
                await asyncio.wait_for(opening, timeout=1.0)
            assert client.connect_blocked_reason() is None  # 无伪冷却
        finally:
            await client.close()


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
        """对端建连但永不回话（臂上 Lua 停摆/半死连接）→ 探活按探活超时封顶返回 False，不落业务超时。

        服务端读一行不回一行，探活 readline 真实挂起、wait_for 封顶分支真正跑满
        （回归 #1119：旧用例用 127.0.0.1:1 拒连即时失败，从未锻炼过封顶）。
        注入短探活超时免真实等 2s；业务超时故意设长，验证探活不借道业务超时
        堵住看门狗/状态条轮询。
        """
        server, port = await _start_echo(responder=lambda _: None)  # 读一行不回一行
        try:
            client = _EchoLineClient("127.0.0.1", port, timeout=30.0, probe_timeout_s=0.1)
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is False
            assert client.is_connected is False  # 可疑连接已断开，下次命令锁内惰性重连
            await client.disconnect()
        finally:
            server.close()

    @pytest.mark.asyncio
    async def test_probe_hanging_connect_times_out_capped(self, monkeypatch):
        """connect 挂起（半通/防火墙丢包，open_connection 永不完成）→ 探活封顶快速返回 False。

        与持锁捷径无关（未持锁、未连接）：monkeypatch 挂起 open_connection 让建连
        永不完成，探活必须按探活超时截断建连快速判 False，不等满业务超时（#1119）。
        """

        async def _hanging_connect(*_args, **_kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(asyncio, "open_connection", _hanging_connect)
        client = _EchoLineClient("127.0.0.1", 1, timeout=30.0, probe_timeout_s=0.1)
        assert await asyncio.wait_for(client.probe(), timeout=1.0) is False
        assert client.is_connected is False
        # 自取消（探活封顶截断建连）作废进冷却（#148）：随后的立即重连被「离线冷却中」快速拒绝
        # （与他方失效不落冷却的语义相反，issue #1037 修复不得改变此分支）
        assert client.connect_blocked_reason() is not None
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_wrong_response_is_false(self):
        """探活命令回执不符 probe_ok → False。"""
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
        assert await client.open() is None or client.is_connected

        holder["writer"].close()  # 对端死亡
        assert await client.probe() is False
        assert client.is_connected is False  # 可疑连接已断开

        await client.disconnect()
        server.close()

    @pytest.mark.asyncio
    async def test_probe_skips_when_business_lock_held(self, wait_until):
        """业务命令持锁期间探活：直接判活（连接在用），不抢锁、不发命令、不断连。

        回归 #95/#91：运动命令持命令锁期间，探活若等锁会被 2s 封顶超时进而
        _close() 断连、打断运动。快速路径让探活在锁占用时立即返回 True。
        """
        server, port = await _start_slow_echo()
        client = _EchoLineClient("127.0.0.1", port, timeout=2.0)
        hold: asyncio.Task | None = None
        try:
            await client.open()
            assert client.is_connected is True

            hold = asyncio.create_task(client.send_command("HOLD"))  # 真实业务命令持锁
            await wait_until(lambda: client.command_busy)
            # 探活必须立即返回 True，不等待锁、不触碰连接
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is True
            assert client.is_connected is True  # 未断连
        finally:
            await client.disconnect()
            if hold is not None:
                hold.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hold
            server.close()

    @pytest.mark.asyncio
    async def test_probe_false_after_consecutive_failures_despite_lock(self, wait_until):
        """重连风暴假绿回归：对端 TCP 能连上但连上即断、不响应命令（臂上 Lua 停摆）。

        高频轮询持续持锁且 writer 常在（刚重连上），旧捷径会常亮假绿；
        连续通信失败达阈值后探活必须无视锁状态判离线。
        """
        server, port = await _start_slow_echo(drop_first_connection=True)
        client = _EchoLineClient("127.0.0.1", port, timeout=2.0)
        hold: asyncio.Task | None = None
        try:
            await client.open()  # TCP 建连成功（对端接受连接）
            assert client.is_connected is True

            for _ in range(2):  # 连续两次通信失败（对端连上即断）
                assert await client.probe() is False

            client.reset_cooldown()  # 本用例只测连续失败后的探活判定，显式越过新通信失败冷却
            await client.open()  # 再次重连成功：writer 存在（风暴现场）
            hold = asyncio.create_task(client.send_command("HOLD"))  # 真实持锁
            await wait_until(lambda: client.command_busy)
            assert client.is_connected is True
            assert await client.probe() is False  # 无修复时此处为 True（假绿）
        finally:
            await client.disconnect()
            if hold is not None:
                hold.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hold
            server.close()

    @pytest.mark.asyncio
    async def test_probe_self_heals_after_transient_outage_when_idle(self):
        """闩锁自愈回归（#1036）：瞬时离线把连续失败推过阈值后，空闲探活不得被冻结。

        时序：对端停摆 → 首轮探活真实事务失败(+1 开冷却) → 冷却期内次轮探活预检快速
        失败(+1 达阈值)。修复前冻结分支先于一切判定：空闲探活也被钉死为 False、
        零 I/O——设备恢复、冷却过期后仍永不真实收发（状态条永久红、标定页探活门控
        409、无自愈路径，违背 08-gui.md「一次成功立即恢复」）；修复后冻结只压持锁
        捷径，空闲照常真实探活——冷却过期后首轮真连成功即清零计数、恢复在线。
        """
        server, port = await _start_slow_echo(drop_first_connection=True)
        clock = _FakeClock()
        client = _FastCoolClient("127.0.0.1", port, timeout=2.0, clock=clock)
        try:
            await client.open()  # 首连（对端接受但读一行即断：设备停摆现场）
            assert client.is_connected is True

            for _ in range(2):  # 闩锁形成：真实失败(+1) + 冷却预检快速失败(+1)
                assert await client.probe() is False
            assert client.consecutive_comm_failures >= 2

            _expire_cooldown(clock)  # 设备恢复现场：冷却过期，第二连起正常回显
            assert await client.probe() is True  # 修复前此处冻结为 False（零 I/O 永不自愈）
            assert client.consecutive_comm_failures == 0  # 首轮成功即清零
            assert client.is_connected is True
        finally:
            await client.disconnect()
            server.close()

    @pytest.mark.asyncio
    async def test_success_clears_failure_count_restores_lock_shortcut(self, wait_until):
        """任一事务成功清零连续失败计数，持锁捷径恢复原语义（不误伤长运动命令）。"""
        server, port = await _start_slow_echo(drop_first_connection=True)
        client = _EchoLineClient("127.0.0.1", port, timeout=2.0)
        hold: asyncio.Task | None = None
        try:
            await client.open()  # 首连（风暴现场）
            assert client.is_connected is True
            for _ in range(2):  # 经真实失败路径预置连续失败计数
                assert await client.probe() is False
            client.reset_cooldown()
            await client.open()  # 恢复连接（正常回显）

            reply = await client.send_command("PING")  # 业务事务成功 → 清零
            assert reply.strip() == "PONG"
            assert client.consecutive_comm_failures == 0

            hold = asyncio.create_task(client.send_command("HOLD"))
            await wait_until(lambda: client.command_busy)
            assert await client.probe() is True  # 恢复"持锁 + writer 在 = 在线"
        finally:
            await client.disconnect()
            if hold is not None:
                hold.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hold
            server.close()


class TestDeadlineCoversFullChain:
    """deadline 全链路（issue #322 行为要求 4）：排队、建连、写入、读取统一封顶。"""

    @pytest.mark.asyncio
    async def test_queued_command_fails_fast_by_own_deadline(self, wait_until):
        """锁被长事务占用时，排队命令按自身超时快速失败，不无限等锁。"""
        server, port = await _start_slow_echo()
        client = _EchoLineClient("127.0.0.1", port, timeout=5.0)
        hold: asyncio.Task | None = None
        try:
            await client.open()
            hold = asyncio.create_task(client.send_command("HOLD"))  # 真实长事务持锁
            await wait_until(lambda: client.command_busy)
            started = asyncio.get_running_loop().time()
            with pytest.raises(ConnectionError, match="排队超时"):
                await client.send_command("PING", timeout=0.2)
            elapsed = asyncio.get_running_loop().time() - started

            assert elapsed < 1.0  # 远小于持锁时长，deadline 覆盖排队段
            # 通道可能只是忙：排队超时不计入通信失败、不打开冷却
            assert client.consecutive_comm_failures == 0
            assert client.connect_blocked_reason() is None
        finally:
            await client.disconnect()
            if hold is not None:
                hold.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hold
            server.close()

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
        await client.open()
        try:
            started = asyncio.get_running_loop().time()
            with pytest.raises(ConnectionError):
                await client.send_command("PING", timeout=0.3)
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
        await client.open()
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

        clock = _FakeClock()
        client = _FastCoolClient("127.0.0.1", port, timeout=1.0, clock=clock)
        with pytest.raises(ConnectionError):
            await client.open()
        assert client.state == "cooldown"

        _expire_cooldown(clock)  # 越过冷却
        hang = asyncio.Event()

        async def _hanging_open_connection(*_args, **_kwargs):
            await hang.wait()

        monkeypatch.setattr(asyncio, "open_connection", _hanging_open_connection)
        opening = asyncio.create_task(client.open())
        await wait_until(lambda: client.state == "half_open")  # 等真连任务进入半开探测

        await client.close()  # 终止关闭打断半开建连
        with pytest.raises(asyncio.CancelledError):
            await opening
