# SPDX-License-Identifier: Apache-2.0
"""假 TCP 行协议服务端单一事实源（issue #1297）。

net/agent/vision 测试树的 asyncio 假服务端收敛于此，消除各处手写
`asyncio.start_server` + readline 一问一答循环骨架的复制：行回显（可选
HOLD 挂起 / 首连即断）、延迟断开、读一行后挂起、持连接探活、拒连端口。
与生产侧 `simulator/net/tcp_line_server.py::TcpLineServer`（#1101）镜像
对称，本 testkit 额外覆盖故障注入面（挂起/断开时机/对端死亡）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Self

# 行回显响应器：一行命令 → 响应文本（None 表示不回话）
EchoResponder = Callable[[str], str | None]
_ConnHandler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


def _default_echo(line: str) -> str:
    """默认行回显：PING→PONG，其余 ECHO:<line>。"""
    return "PONG" if line == "PING" else f"ECHO:{line}"


class FakeLineServer:
    """假 TCP 行协议服务端句柄（生命周期 + 端口，支持 async with）。

    close() 取消仍挂起的 handler 任务后再 wait_closed（handler 挂在 sleep/读上时
    wait_closed 会一直等，替代调用方手写 handler_tasks 清理）。
    """

    def __init__(self, host: str, port: int, handler: _ConnHandler) -> None:
        self._host = host
        self._port = port
        self._handler = handler
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def port(self) -> int:
        """实际监听端口（start 后可用）。"""
        if self._server is None:
            raise RuntimeError("服务未启动")
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, self._host, self._port)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None  # handler 在 asyncio 任务中运行
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        await self._handler(reader, writer)

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        pending = tuple(self._tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


async def refused_port() -> int:
    """拿一个已关闭的端口（connect 毫秒级 RST 失败现场）。"""
    server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()
    return port


async def start_echo_server(
    responder: EchoResponder | None = None,
    *,
    hang_command: str | None = None,
    hang_s: float = 30.0,
    drop_first_connection: bool = False,
    port: int = 0,
) -> FakeLineServer:
    """行回显服务端：每行交给 responder 回话（默认 PING→PONG / 其余 ECHO:<line>）。

    hang_command 收到后挂起 hang_s 不响应（让客户端事务真实持锁）；
    drop_first_connection=True 时首连读一行即关（对端连上即断的停摆现场），
    后续连接正常回显。
    """
    if responder is None:
        responder = _default_echo
    conns = 0

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal conns
        conns += 1
        try:
            if drop_first_connection and conns == 1:
                await reader.readline()  # 首连：读一行即关（对端连上即断）
                return
            while True:
                line = await reader.readline()
                if not line:
                    return
                cmd = line.decode("ascii").strip()
                if cmd == hang_command:
                    await asyncio.sleep(hang_s)  # 挂起不发响应：命令锁被真实持有
                    continue
                reply = responder(cmd)
                if reply is not None:
                    writer.write((reply + "\n").encode("ascii"))
                    await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    fake = FakeLineServer("127.0.0.1", port, _handle)
    await fake.start()
    return fake


async def start_delayed_drop_server(delay_s: float, *, port: int = 0) -> tuple[FakeLineServer, list[str]]:
    """能建连但收到一行命令后延迟断开的故障服务端；返回服务端与收到的命令列表。"""
    commands: list[str] = []

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = await reader.readline()
        commands.append(line.decode("ascii").strip())
        await asyncio.sleep(delay_s)
        writer.close()
        await writer.wait_closed()

    fake = FakeLineServer("127.0.0.1", port, _handle)
    await fake.start()
    return fake, commands


async def start_hang_server(*, port: int = 0) -> FakeLineServer:
    """读一行后挂起不响应（锁占用/对端不响应现场）。"""

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readline()
            await asyncio.sleep(30)
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    fake = FakeLineServer("127.0.0.1", port, _handle)
    await fake.start()
    return fake


class HeldConnection:
    """持连接句柄：暴露接入的 writer，供测试模拟对端死亡。"""

    def __init__(self) -> None:
        self.writer: asyncio.StreamWriter | None = None


async def start_hold_conn_server(*, port: int = 0) -> tuple[FakeLineServer, HeldConnection]:
    """接受连接后挂住读 EOF 不响应（探活对端死亡现场）；held.writer 暴露对端。"""
    held = HeldConnection()

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        held.writer = writer
        try:
            await reader.read(1024)
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass

    fake = FakeLineServer("127.0.0.1", port, _handle)
    await fake.start()
    return fake, held
