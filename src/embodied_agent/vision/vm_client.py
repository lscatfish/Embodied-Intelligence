"""VisionMaster TCP 客户端。纯连接层 + 解析层，不做决策。"""

from __future__ import annotations

import socket
from pathlib import Path

from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject


class VmResponseParser:
    """把 VM 原始响应字符串解析为 VisionObject 列表。

    当前格式：每行一个物体，CRLF 分隔。
    行格式：BRANCH;<CMD>;<X>;<Y>;<W>;<H>;<ANGLE>;

    协议变化时只需修改此类，VmClient 和业务层不动。
    """

    def parse(self, raw: str, command: str) -> list[VisionObject]:
        """解析完整响应（可能多行），返回物体列表。"""
        objects: list[VisionObject] = []
        for line in raw.split("\r\n"):
            line = line.strip()
            if not line:
                continue
            obj = self._parse_line(line, command)
            if obj is not None:
                objects.append(obj)
        return objects

    def _parse_line(self, line: str, command: str) -> VisionObject | None:
        """解析单行。当前格式：BRANCH;CMD;X;Y;[W;H;ANGLE;]"""
        fields = [f for f in line.split(";") if f != ""]
        if len(fields) < 4:
            return None
        try:
            x, y = float(fields[2]), float(fields[3])
        except ValueError:
            return None
        w = float(fields[4]) if len(fields) > 4 else 0.0
        h = float(fields[5]) if len(fields) > 5 else 0.0
        angle = float(fields[6]) if len(fields) > 6 else 0.0

        color = self._extract_color(command)
        if command.startswith("B_"):
            return BlockObject(x=x, y=y, width=w, height=h, angle=angle, color=color)
        if command.startswith("T_"):
            return TrayObject(x=x, y=y, width=w, height=h, angle=angle, color=color)
        return VisionObject(x=x, y=y, width=w, height=h, angle=angle)

    @staticmethod
    def _extract_color(command: str) -> str:
        """从命令中提取颜色：B_RED → red"""
        return command.split("_", 1)[1].lower() if "_" in command else ""


class VmClient:
    """VisionMaster TCP 客户端。

    职责：连接管理 + 发命令 + 收原始字符串 + 解析。
    不做：决策（交给 Agent）。
    """

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 5.0,
        image_dir: str = "./data/images",
        parser: VmResponseParser | None = None,
    ):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._image_dir = Path(image_dir)
        self._parser = parser or VmResponseParser()
        self._sock: socket.socket | None = None

    # ─── 连接管理 ───

    def connect(self) -> bool:
        """建立 TCP 连接。"""
        if self._sock is not None:
            return True
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(self._timeout)
            sock.connect((self._host, self._port))
            self._sock = sock
            return True
        except OSError:
            self._sock = None
            return False

    def disconnect(self) -> None:
        """断开连接。"""
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    @property
    def is_connected(self) -> bool:
        """当前是否已连接。"""
        return self._sock is not None

    # ─── 底层收发 ───

    def send_raw(self, command: str) -> str:
        """发送命令，等待原始响应字符串（可能多行）。

        自动追加 \\r\\n，等待直到收到完整响应。
        超时/断连时抛 ConnectionError。
        """
        if self._sock is None:
            raise ConnectionError("VM 未连接")
        try:
            self._sock.sendall((command + "\r\n").encode("ascii"))
            return self._recv_response()
        except OSError as exc:
            self.disconnect()
            raise ConnectionError(f"VM 通信失败: {exc}") from exc

    def _recv_response(self) -> str:
        """接收完整响应（以 \\r\\n 结尾）。"""
        assert self._sock is not None
        buf = b""
        while True:
            chunk = self._sock.recv(4096)
            if not chunk:
                self.disconnect()
                raise ConnectionError("VM 断开连接")
            buf += chunk
            if b"\r\n" in buf:
                break
            if len(buf) > 4096:
                break
        return buf.decode("ascii", errors="replace")

    # ─── 业务方法 ───

    def detect(self, command: str) -> list[VisionObject]:
        """发送检测命令，返回解析后的物体列表。"""
        raw = self.send_raw(command)
        return self._parser.parse(raw, command)

    def detect_block(self, color: str) -> list[BlockObject]:
        """检测源区指定颜色。发送 B_{COLOR}。"""
        results = self.detect(f"B_{color.upper()}")
        return [obj for obj in results if isinstance(obj, BlockObject)]

    def detect_tray(self, color: str) -> list[TrayObject]:
        """检测目标区指定颜色。发送 T_{COLOR}。"""
        results = self.detect(f"T_{color.upper()}")
        return [obj for obj in results if isinstance(obj, TrayObject)]

    def capture_task_card(self, wait_timeout: float = 3.0) -> str:
        """触发任务卡拍照，等待新图片生成后返回路径。

        先记录拍照前的最新图片，发送 CAPTURE 后轮询等待出现更新的图片，
        避免 VM 尚未存好新图时读到上一次拍照的旧图。超时则返回当前最新图片。
        """
        before = self._latest_image()
        self.send_raw("CAPTURE")
        return self._wait_for_new_image(before, wait_timeout)

    def _wait_for_new_image(self, before: str, timeout: float) -> str:
        """轮询等待比 before 更新（mtime 更大）的图片。"""
        import time

        before_mtime = Path(before).stat().st_mtime if before and Path(before).exists() else 0.0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            latest = self._latest_image()
            if latest and Path(latest).exists() and Path(latest).stat().st_mtime > before_mtime:
                return latest
            time.sleep(0.1)
        return self._latest_image()

    def _latest_image(self) -> str:
        """读取图片目录中最新的 jpeg 文件。"""
        if not self._image_dir.exists():
            return ""
        images = sorted(self._image_dir.glob("*.jpeg"), key=lambda p: p.name, reverse=True)
        return str(images[0]) if images else ""
