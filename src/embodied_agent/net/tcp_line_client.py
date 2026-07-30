"""行分隔 TCP 客户端基类：连接 / 锁内惰性重连 / 一问一答 transact / 模板探活。

子类提供协议差异：分隔符（_DELIMITER）、探活命令与成功判定（_probe_command/_probe_ok）、
各自的协议解析。VmClient（CRLF）与 RobotClient（LF）共用本基类。

探活复用业务连接（同一把命令锁、同一条 socket），不开独立短连接——
VM/AUBO 是单客户端服务端，业务连接占着槽位时独立连接拿不到响应，会假离线
（首页状态条红、标定页拍照却成功的根因）。探活整体 _PROBE_TIMEOUT_S 封顶，
离线时锁内惰性建连也被截断，不会等满业务超时堵死业务命令。
"""

from __future__ import annotations

import asyncio

# 探活整体封顶（秒，含锁内惰性建连）：远短于业务超时，状态条轮询才不会卡住业务
_PROBE_TIMEOUT_S = 2.0


class TcpLineClient:
    """行分隔 TCP 客户端基类（全异步，一问一答串行）。"""

    _DELIMITER: bytes = b"\n"  # 子类覆盖（VM 为 b"\r\n"）
    _PROBE_TIMEOUT_S: float = _PROBE_TIMEOUT_S

    def __init__(self, host: str, port: int, timeout: float = 5.0, logger=None):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._cmd_lock = asyncio.Lock()
        self._logger = logger  # AgentLogger | None（None 时 @logged 零开销透传）

    # ─── 连接生命周期（共性） ───

    async def _open(self) -> None:
        """主动建立连接。失败抛 ConnectionError（软失败语义由调用方决定）。"""
        if self._writer is not None:
            return
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), timeout=self._timeout
            )
        except (OSError, asyncio.TimeoutError) as exc:
            self._reader = None
            self._writer = None
            raise ConnectionError(f"无法连接 {self._host}:{self._port}: {exc}") from exc

    async def disconnect(self) -> None:
        """断开连接。"""
        await self._close()

    async def _close(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except (OSError, ConnectionError):
                pass
        self._reader = None
        self._writer = None

    @property
    def is_connected(self) -> bool:
        """当前是否已连接。"""
        return self._writer is not None

    # ─── 一问一答（共性） ───

    async def _transact_line(self, command: str, *, timeout: float | None = None) -> str:
        """写一行（追加 _DELIMITER）+ 带超时读一行。EOF 抛 ConnectionError。

        不含锁与惰性重连——由调用方（send_raw/_send_command）持锁并先确保连接。
        """
        assert self._writer is not None and self._reader is not None
        self._writer.write(command.encode("ascii") + self._DELIMITER)
        await self._writer.drain()
        line = await asyncio.wait_for(self._reader.readline(), timeout=timeout or self._timeout)
        if not line:
            raise ConnectionError("对端断开连接")
        return line.decode("ascii", errors="replace")

    # ─── 模板探活（复用业务连接） ───

    async def probe(self) -> bool:
        """探活：在业务连接上发探活命令、读一行、子类判定成功。整体 2s 封顶，失败返回 False。

        复用业务连接与命令锁（锁内惰性重连），不开独立连接——单客户端服务端
        （VM/AUBO）下独立连接拿不到响应会假离线。探活是廉价只读往返，任何收发
        失败（超时/EOF/重置）即判定业务连接可疑并断开（下次命令锁内惰性重连）——
        Windows 上半开常表现为 readline 超时而非 EOF，不断开会让 is_connected 假在线。

        业务命令持锁期间不抢锁、不探活：锁被占用说明业务命令正在用连接（运动/拍照
        等可能远超 2s），探活若等锁会被 2s 封顶超时、进而 _close() 断连打断正在
        进行的运动（#95 任务流程退出、#91 调试 jog 中断）。持锁=连接在用=在线，
        直接返回 True 既不干扰业务，也不误判离线。
        """
        # 锁被占用 = 业务命令在跑 = 连接正在被使用 = 在线；不抢锁避免与长运动竞争
        if self._cmd_lock.locked():
            return True
        try:
            resp = await asyncio.wait_for(self._probe_transact(), timeout=self._PROBE_TIMEOUT_S)
        except (OSError, asyncio.TimeoutError, ConnectionError):
            await self._close()
            return False
        return self._probe_ok(resp)

    async def _probe_transact(self) -> str:
        """探活收发：默认走基类锁内惰性重连 + transact。子类可覆盖以套用自身命令路径
        （如 RobotClient 走带 shield 的 _send_command，保证取消时流不错位）。"""
        async with self._cmd_lock:
            if self._writer is None or self._reader is None:
                await self._open()
            return await self._transact_line(self._probe_command(), timeout=self._PROBE_TIMEOUT_S)

    # ─── 子类钩子 ───

    def _probe_command(self) -> str:
        raise NotImplementedError

    def _probe_ok(self, resp: str) -> bool:
        raise NotImplementedError
