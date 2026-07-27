"""VisionMaster TCP 客户端（asyncio 原生）。纯连接层，协议解析交给 VmProtocol 策略。

职责：连接管理 + 发命令 + 收原始字符串。
不做：协议解析（VmProtocol）、决策（VisionService / 任务对象）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from embodied_agent.logging_utils import logged
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import DetectResult
from embodied_agent.vision.protocol import VmProtocol, VmProtocolV2

# 探活独立短连接超时（秒）：必须远短于业务超时，状态条轮询才不会卡住业务
_PROBE_TIMEOUT_S = 2.0


class VmClient:
    """VisionMaster TCP 客户端（全异步）。

    一问一答串行：每条请求以 CRLF 结尾，持续缓存字节直到 ``\\r\\n`` 提取完整报文。
    """

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 5.0,
        image_dir: str = "./data/images",
        protocol: VmProtocol | None = None,
        capture_cmd: str = "CAPTURE",
        logger=None,
    ):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._image_dir = Path(image_dir)
        self._protocol = protocol or VmProtocolV2()
        self._capture_cmd = capture_cmd
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._cmd_lock = asyncio.Lock()
        self._logger = logger  # AgentLogger | None

    # ─── 连接管理 ───

    async def connect(self) -> bool:
        """建立 TCP 连接。"""
        if self._writer is not None:
            return True
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), timeout=self._timeout
            )
            return True
        except (OSError, asyncio.TimeoutError):
            self._reader = None
            self._writer = None
            return False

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

    async def apply_config(self, *, host: str, port: int, timeout: float, image_dir: str) -> None:
        """热更新连接参数：host/port 变化时断开并尝试重连一次（失败不抛，后续调用报未连接）。"""
        self._timeout = timeout
        self._image_dir = Path(image_dir)
        if (host, port) == (self._host, self._port):
            return
        self._host, self._port = host, port
        await self._close()
        await self.connect()

    async def probe(self) -> bool:
        """探活：**独立短连接**做真实收发往返（2s 超时，不占用业务连接与命令锁）。

        状态条高频轮询场景下，若复用业务连接，VM 离线/半开时探活会在锁内
        等满业务超时（5s），把所有视觉命令堵死（前端周期性卡死的根因之一）；
        且探活失败会 `_close()` 误断本可用的业务连接（预检与状态条显示矛盾
        的根因）。独立连接同时验证了"服务端能接受新连接"。
        只查 socket 存在性会被 TCP 半开连接欺骗，必须有真实响应才算在线。
        协议 4.3：非法命令必有 `ERROR;0;CMD` 回执，发 "PING" 无副作用。
        """
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), timeout=_PROBE_TIMEOUT_S
            )
        except (OSError, asyncio.TimeoutError):
            return False
        try:
            writer.write(b"PING\r\n")
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), timeout=_PROBE_TIMEOUT_S)
            return bool(line)
        except (OSError, asyncio.TimeoutError):
            return False
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, ConnectionError):
                pass

    # ─── 底层收发 ───

    @logged("vm", level="debug")
    async def send_raw(self, command: str) -> str:
        """发送命令（自动追加 CRLF），读取一条完整响应报文（一问一答串行）。

        超时/断连时抛 ConnectionError；响应内容的对错由 VmProtocol 判定。
        锁内惰性重连：断连时先尝试重建连接（与 RobotClient 一致）。
        """
        async with self._cmd_lock:
            if self._writer is None or self._reader is None:
                await self.connect()
            if self._writer is None or self._reader is None:
                raise ConnectionError("VM 未连接")
            try:
                return await self._transact(command)
            except (OSError, asyncio.TimeoutError) as exc:
                await self._close()
                raise ConnectionError(f"VM 通信失败: {exc}") from exc

    async def _transact(self, command: str) -> str:
        assert self._writer is not None and self._reader is not None
        self._writer.write((command + "\r\n").encode("ascii"))
        await self._writer.drain()
        # 持续缓存字节直到 \r\n，一条完整报文（协议 V2.0 为单报文）
        line = await asyncio.wait_for(self._reader.readline(), timeout=self._timeout)
        if not line:
            await self._close()
            raise ConnectionError("VM 断开连接")
        return line.decode("ascii", errors="replace")

    # ─── 业务方法 ───

    @logged("vm", level="debug")
    async def detect_objects(self, color: str) -> DetectResult:
        """检测当前视野中指定颜色的所有目标。接受中文（红）或英文（red）。

        VM 不感知区域：方块还是托盘由机械臂所在拍照位决定，
        类型包装由 VisionService 按区域上下文完成。
        """
        command = self._protocol.build_detect(to_en(color))
        raw = await self.send_raw(command)
        return self._protocol.parse_detect(raw, command)

    @logged("vm", level="debug")
    async def capture_task_card(self, wait_timeout: float = 3.0) -> str:
        """触发拍照，等待新图片生成后返回路径。

        先记录拍照前的最新图片，发送拍照命令后轮询等待出现更新的图片，
        避免 VM 尚未存好新图时读到上一次拍照的旧图（图片命名
        00_YYYYMMDDhhmmssXXXX.jpeg，VM 侧有保存上限，旧图可能是悬空文件）。
        """
        before = self._latest_image()
        command = self._protocol.build_capture(self._capture_cmd)
        raw = await self.send_raw(command)
        self._protocol.parse_capture(raw)
        return await self._wait_for_new_image(before, wait_timeout)

    async def _wait_for_new_image(self, before: str, timeout: float) -> str:
        """轮询等待比 before 更新（mtime 更大）的图片。"""
        before_mtime = Path(before).stat().st_mtime if before and Path(before).exists() else 0.0
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            latest = self._latest_image()
            if latest and Path(latest).exists() and Path(latest).stat().st_mtime > before_mtime:
                return latest
            await asyncio.sleep(0.1)
        return self._latest_image()

    def _latest_image(self) -> str:
        """读取图片目录中最新的 00_*.jpeg 文件（按文件名倒序 = 时间戳倒序）。"""
        if not self._image_dir.exists():
            return ""
        images = sorted(self._image_dir.glob("00_*.jpeg"), key=lambda p: p.name, reverse=True)
        return str(images[0]) if images else ""
