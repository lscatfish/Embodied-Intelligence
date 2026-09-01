# SPDX-License-Identifier: Apache-2.0
"""一问一答行协议 TCP 服务端骨架（issue #1101）。

robot_server / vision_server 连接与生命周期骨架的唯一实现，与 Agent 侧
`embodied_agent/net/tcp_line_client.py::TcpLineClient` 镜像对称（两个真实
客户端共用一个客户端基类，两个仿真服务端共用一个服务端基类）：readline
一问一答读写循环、超长帧回执断连（#1096）、close_clients 全量断连（#1100）、
start/close/async with/port。

不共享的边界（ADR 0017 决策 3）：协议报文构造与回执格式归各服务端——Agent
发包侧与 sim 收包侧各自维护同一线路协议，由 e2e 锁字节防漂移。子类实现三个
钩子：

- `_handle_line(line) -> str`：一行请求 → 完整 ASCII 响应报文（含行结束符）
- `_long_line_response() -> str`：超长无换行帧（>64KB 行限）回执报文（含行结束符）
- `_log_started()`：监听启动日志（各服务语义不同）

ascii 编码统一由本骨架承担（#1096 的事故点：非 ASCII 回显曾让 encode 抛
UnicodeEncodeError 逃逸成裸断，回执内容消毒归子类 `sanitize_command_echo`）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Self

logger = logging.getLogger(__name__)


class TcpLineServer:
    """一问一答行协议 TCP 服务端骨架（asyncio）。

    start()/close() 或 async with 管理生命周期；port=0 时由系统分配端口，
    start 后经 port 属性读取实际端口。
    """

    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self._server: asyncio.Server | None = None

    @property
    def port(self) -> int:
        """实际监听端口（start 后可用）。"""
        if self._server is None or not self._server.sockets:
            raise RuntimeError("服务未启动")
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        """启动监听。"""
        self._server = await asyncio.start_server(self._handle_client, self._host, self._port)
        self._log_started()

    async def close(self) -> None:
        """停止监听并断开所有客户端连接（close_clients 含接入中连接，#1100）。"""
        if self._server is not None:
            self._server.close()
            # close_clients（3.13+）：关闭 server._clients 权威集合里的全部连接——含
            # "已 accept 但 handler 尚未登记"的接入中连接。旧 _writers 快照只覆盖已
            # 登记写者，漏掉的连接 readline 阻塞致 wait_closed 永不返回（#1100 竞态）
            self._server.close_clients()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ---------- 骨架钩子（子类实现） ----------

    def _log_started(self) -> None:
        """监听启动日志（子类按服务语义记录）。"""
        raise NotImplementedError

    async def _handle_line(self, line: str) -> str:
        """一行请求 → 完整 ASCII 响应报文（含行结束符）。"""
        raise NotImplementedError

    def _long_line_response(self) -> str:
        """超长无换行帧回执报文（含行结束符）。"""
        raise NotImplementedError

    # ---------- 连接处理 ----------

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        logger.debug("客户端接入: %s", peer)
        try:
            while True:
                try:
                    raw = await reader.readline()
                except ValueError:
                    # 超过 StreamReader 64KB 行限且无换行：帧已失控无法重新同步，
                    # 回执后断连（客户端重连恢复），不令异常逃逸裸断（issue #1096）
                    writer.write(self._long_line_response().encode("ascii"))
                    await writer.drain()
                    break
                if not raw:
                    break
                line = raw.decode("ascii", errors="replace").rstrip("\r\n")
                response = await self._handle_line(line)
                logger.debug("%s -> %s", line, response.rstrip("\r\n"))
                writer.write(response.encode("ascii"))
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()
