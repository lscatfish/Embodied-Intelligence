"""VisionMaster TCP 客户端（asyncio 原生）。纯连接层，协议解析交给 VmProtocol 策略。

职责：连接管理 + 发命令 + 收原始字符串。
不做：协议解析（VmProtocol）、决策（VisionService / 任务对象）。
继承 TcpLineClient 复用连接/锁/transact/探活；CRLF 分隔，探活发 PING 拿 ERROR 回执。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from embodied_agent.logging_utils import logged
from embodied_agent.net.tcp_line_client import TcpLineClient
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import DetectResult
from embodied_agent.vision.protocol import VmProtocol, VmProtocolV2


class VmClient(TcpLineClient):
    """VisionMaster TCP 客户端（全异步）。

    一问一答串行：每条请求以 CRLF 结尾，持续缓存字节直到 ``\\r\\n`` 提取完整报文。
    """

    _DELIMITER = b"\r\n"

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 5.0,
        image_dir: str = "./data/real",
        protocol: VmProtocol | None = None,
        capture_cmd: str = "CAPTURE",
        logger=None,
    ):
        super().__init__(host, port, timeout=timeout, logger=logger)
        self._image_dir = Path(image_dir)
        self._protocol = protocol or VmProtocolV2()
        self._capture_cmd = capture_cmd

    # ─── 连接管理 ───

    async def connect(self) -> bool:
        """建立 TCP 连接（软失败：连不上返回 False 不抛，与启动语义一致）。"""
        try:
            await self._open()
            return True
        except ConnectionError:
            return False

    async def apply_config(self, *, host: str, port: int, timeout: float, image_dir: str) -> None:
        """热更新连接参数：host/port 变化时断开并尝试重连一次（失败不抛，后续调用报未连接）。"""
        self._timeout = timeout
        self._image_dir = Path(image_dir)
        if (host, port) == (self._host, self._port):
            return
        self._host, self._port = host, port
        await self._close()
        await self.connect()

    # ─── 探活（复用业务连接：PING → 协议 4.3 保证 ERROR 回执，非空即活） ───

    def _probe_command(self) -> str:
        return "PING"

    def _probe_ok(self, resp: str) -> bool:
        return bool(resp)

    # ─── 底层收发 ───

    @logged("vm", level="debug")
    async def send_raw(self, command: str) -> str:
        """发送命令（自动追加 CRLF），读取一条完整响应报文（一问一答串行）。

        超时/断连时抛 ConnectionError；响应内容的对错由 VmProtocol 判定。
        锁内惰性重连：断连时先尝试重建连接。
        """
        async with self._cmd_lock:
            if self._writer is None or self._reader is None:
                await self.connect()
            if self._writer is None or self._reader is None:
                raise ConnectionError("VM 未连接")
            try:
                return await self._transact(command)
            except (OSError, asyncio.TimeoutError, ConnectionError) as exc:
                await self._close()
                raise ConnectionError(f"VM 通信失败: {exc}") from exc

    async def _transact(self, command: str) -> str:
        """复用基类行事务（CRLF 由 _DELIMITER 提供）。"""
        return await self._transact_line(command)

    # ─── 业务方法 ───

    @logged("vm", level="debug")
    async def detect_objects(self, color: str) -> DetectResult:
        """检测当前视野中指定颜色的所有目标。接受中文（红）或英文（red）。

        VM 不感知区域：方块还是托盘由机械臂所在的拍照位决定，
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
        """读取图片目录中最新的 00_*.jpeg / 00_*.jpg 文件（按文件名倒序 = 时间戳倒序）。"""
        if not self._image_dir.exists():
            return ""
        images = sorted(
            [*self._image_dir.glob("00_*.jpeg"), *self._image_dir.glob("00_*.jpg")],
            key=lambda p: p.name,
            reverse=True,
        )
        return str(images[0]) if images else ""
