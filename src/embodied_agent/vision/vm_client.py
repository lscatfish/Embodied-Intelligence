"""VisionMaster TCP 客户端（asyncio 原生）。纯连接层 + 解析层，不做决策。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from embodied_agent.logging_utils import logged
from embodied_agent.vision.colors import to_en
from embodied_agent.vision.models import BlockObject, DetectResult, TrayObject, VisionObject


class VmProtocolError(RuntimeError):
    """VM 返回 ERR 或响应无法解析。"""


class VmResponseParser:
    """把 VM 原始响应字符串解析为 VisionObject 列表。

    兼容两种格式（协议变了只改这里）：
    - 联调格式（V1.1 第 4 节）：``BRANCH;<CMD>;<X>;<Y>;[<W>;<H>;<ANGLE>;]``，每行一个物体
    - 正式格式（V1.1 第 5 节）：``OK;<CMD>;<X>;<Y>;<RZ>;<SCORE>`` / ``NG;<CMD>;<原因>`` / ``ERR;<原因>``
    """

    def parse(self, raw: str, command: str) -> DetectResult:
        """解析完整响应（可能多行），返回 DetectResult（objects + not_found）。"""
        result = DetectResult(command=command)
        for line in raw.replace("\r\n", "\n").split("\n"):
            line = line.strip()
            if not line:
                continue
            obj = self._parse_line(line, command, result)
            if obj is not None:
                result.objects.append(obj)
        result.not_found = not result.objects
        return result

    def _parse_line(self, line: str, command: str, result: DetectResult) -> VisionObject | None:
        """解析单行。BRANCH/OK 行返回物体；NG 行标记 not_found；ERR 行抛异常。"""
        fields = [f for f in line.split(";") if f != ""]
        if not fields:
            return None
        head = fields[0].upper()
        if head == "ERR":
            raise VmProtocolError(f"VM 返回错误: {line}")
        if head == "NG":
            return None  # 未检测到目标，不是错误
        if head not in ("BRANCH", "OK"):
            return None  # 未知行（如 END），忽略
        if len(fields) < 4:
            return None
        try:
            x, y = float(fields[2]), float(fields[3])
        except ValueError:
            return None
        w = self._safe_float(fields, 4)
        h = self._safe_float(fields, 5)
        angle = self._safe_float(fields, 6)

        color = self._extract_color(command)
        if command.startswith("B_"):
            return BlockObject(x=x, y=y, width=w, height=h, angle=angle, color=color)
        if command.startswith("T_"):
            return TrayObject(x=x, y=y, width=w, height=h, angle=angle, color=color)
        return VisionObject(x=x, y=y, width=w, height=h, angle=angle)

    @staticmethod
    def _safe_float(fields: list[str], idx: int) -> float:
        if len(fields) <= idx:
            return 0.0
        try:
            return float(fields[idx])
        except ValueError:
            return 0.0

    @staticmethod
    def _extract_color(command: str) -> str:
        """从命令中提取颜色：B_RED → red"""
        return command.split("_", 1)[1].lower() if "_" in command else ""


class VmClient:
    """VisionMaster TCP 客户端（全异步）。

    职责：连接管理 + 发命令 + 收原始字符串 + 解析。
    不做：决策（交给 VisionService / 任务对象）。
    """

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 5.0,
        image_dir: str = "./data/images",
        parser: VmResponseParser | None = None,
        capture_cmd: str = "CAPTURE",
        idle_read_ms: int = 200,
        logger=None,
    ):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._image_dir = Path(image_dir)
        self._parser = parser or VmResponseParser()
        self._capture_cmd = capture_cmd
        self._idle_read_s = idle_read_ms / 1000.0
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

    # ─── 底层收发 ───

    @logged("vm", level="debug")
    async def send_raw(self, command: str) -> str:
        """发送命令（自动追加 CRLF），读取完整响应（一问一答串行）。

        VM 可能逐行返回多个物体：先按命令超时读首行，
        随后在 idle 窗口内继续收集后续行，窗口结束返回全部。
        超时/断连时抛 ConnectionError；VM 返回 ERR 时抛 VmProtocolError。
        """
        if self._writer is None or self._reader is None:
            raise ConnectionError("VM 未连接")
        async with self._cmd_lock:
            try:
                return await self._transact(command)
            except (OSError, asyncio.TimeoutError) as exc:
                await self._close()
                raise ConnectionError(f"VM 通信失败: {exc}") from exc

    async def _transact(self, command: str) -> str:
        assert self._writer is not None and self._reader is not None
        self._writer.write((command + "\r\n").encode("ascii"))
        await self._writer.drain()
        lines: list[bytes] = []
        # 首行：命令超时（VM 执行检测需要时间）
        first = await asyncio.wait_for(self._reader.readline(), timeout=self._timeout)
        if not first:
            await self._close()
            raise ConnectionError("VM 断开连接")
        lines.append(first)
        # 后续行：idle 窗口收集（多物体逐行返回场景）
        while True:
            try:
                line = await asyncio.wait_for(self._reader.readline(), timeout=self._idle_read_s)
            except asyncio.TimeoutError:
                break
            if not line:
                break
            lines.append(line)
        return b"".join(lines).decode("ascii", errors="replace")

    # ─── 业务方法 ───

    @logged("vm", level="debug")
    async def detect(self, command: str) -> DetectResult:
        """发送检测命令，返回 DetectResult（objects + not_found）。"""
        raw = await self.send_raw(command)
        return self._parser.parse(raw, command)

    @logged("vm", level="debug")
    async def detect_block(self, color: str) -> DetectResult:
        """检测源区指定颜色方块。接受中文（红）或英文（red）。"""
        result = await self.detect(f"B_{to_en(color)}")
        result.objects = [obj for obj in result.objects if isinstance(obj, BlockObject)]
        return result

    @logged("vm", level="debug")
    async def detect_tray(self, color: str) -> DetectResult:
        """检测目标区指定颜色托盘。接受中文或英文。"""
        result = await self.detect(f"T_{to_en(color)}")
        result.objects = [obj for obj in result.objects if isinstance(obj, TrayObject)]
        return result

    @logged("vm", level="debug")
    async def capture_task_card(self, wait_timeout: float = 3.0) -> str:
        """触发任务卡拍照，等待新图片生成后返回路径。

        先记录拍照前的最新图片，发送拍照命令后轮询等待出现更新的图片，
        避免 VM 尚未存好新图时读到上一次拍照的旧图。超时则返回当前最新图片。
        """
        before = self._latest_image()
        await self.send_raw(self._capture_cmd)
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
        """读取图片目录中最新的 jpeg 文件。"""
        if not self._image_dir.exists():
            return ""
        images = sorted(self._image_dir.glob("*.jpeg"), key=lambda p: p.name, reverse=True)
        return str(images[0]) if images else ""
