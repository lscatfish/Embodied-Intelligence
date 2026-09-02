# SPDX-License-Identifier: Apache-2.0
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
from embodied_agent.vision.image_selector import latest_capture_image
from embodied_agent.vision.models import DetectResult
from embodied_agent.vision.vm.protocol import VmProtocol, VmProtocolV2
from robot_protocol.colors import to_en


class VmClient(TcpLineClient):
    """VisionMaster TCP 客户端（全异步）。

    一问一答串行：每条请求以 CRLF 结尾，持续缓存字节直到 ``\\r\\n`` 提取完整报文。
    """

    DELIMITER = b"\r\n"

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
            await self.open()
            return True
        except ConnectionError:
            return False

    async def apply_config(self, *, host: str, port: int, timeout: float, image_dir: str) -> None:
        """热更新连接参数：host/port 变化时断开并尝试重连一次（失败不抛，后续调用报未连接）。

        换地址时清除连接冷却：新地址不背旧地址的离线冷却，下面的 connect 才能立即真连。
        """
        self._timeout = timeout
        self.set_image_dir(image_dir)
        if (host, port) == (self._host, self._port):
            return
        self._host, self._port = host, port
        self.reset_cooldown()
        await self._close()
        await self.connect()

    def set_image_dir(self, image_dir: str) -> None:
        """热更新 VM 拍照图片目录，不改变连接状态。"""
        self._image_dir = Path(image_dir)

    # ─── 探活（复用业务连接：PING → 协议 4.3 保证 ERROR 回执，非空即活） ───

    def probe_command(self) -> str:
        return "PING"

    def probe_ok(self, resp: str) -> bool:
        return bool(resp)

    # ─── 底层收发 ───

    @logged("vm", level="debug")
    async def send_command(self, command: str, *, timeout: float | None = None) -> str:
        """发送命令（自动追加 CRLF），读取一条完整响应报文（一问一答串行）。

        超时/断连时抛 ConnectionError；响应内容的对错由 VmProtocol 判定。
        shield/锁/惰性重连/代次校验由基类 send_command 提供（顺带覆盖取消时流一致）。
        """
        return await super().send_command(command, timeout=timeout)

    # ─── 业务方法 ───

    @logged("vm", level="debug")
    async def detect_objects(self, color: str) -> DetectResult:
        """检测当前视野中指定颜色的所有目标。接受中文（红）或英文（red）。

        VM 不感知区域：方块还是托盘由机械臂所在的拍照位决定，
        类型包装由 VisionService 按区域上下文完成。
        """
        command = self._protocol.build_detect(to_en(color))
        raw = await self.send_command(command)
        return self._protocol.parse_detect(raw, command)

    @logged("vm", level="debug")
    async def capture_task_card(self, wait_timeout: float = 3.0) -> str:
        """触发拍照，等待新图片生成后返回路径。

        先记录拍照前的最新图片，发送拍照命令后轮询等待出现更新的图片，
        避免 VM 尚未存好新图时读到上一次拍照的旧图（图片命名
        00_YYYYMMDDhhmmssXXXX.jpeg，VM 侧有保存上限，旧图可能是悬空文件）。
        超时未等到新图返回空字符串（回执成功 ≠ 文件已落盘，协议 §8.2 弱解析），
        调用方按失败处理（任务对象播报失败、标定抛 CaptureError、REST 502）。
        """
        before = self._latest_image()
        command = self._protocol.build_capture(self._capture_cmd)
        raw = await self.send_command(command)
        self._protocol.parse_capture(raw)
        return await self._wait_for_new_image(before, wait_timeout)

    async def _wait_for_new_image(self, before: str, timeout: float) -> str:
        """轮询等待出现比 before 更新的图片；超时返回 ""（未等到新图）。

        "出现新图"判定用名字差异（目录按名字最新的文件 ≠ before）而非 mtime：
        拍照文件名 00_YYYYMMDDhhmmssXXXX.jpeg 时间编码且单调递增，名字即时序；
        Windows 文件时间戳粒度下后写入文件的 mtime 可能 ≤ 参考图（#1282），
        严格 st_mtime > 比较会漏判导致空超时。名字差异不受 mtime 平手/反序影响。
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            latest = self._latest_image()
            if latest and latest != before and Path(latest).exists():
                return latest
            await asyncio.sleep(0.1)
        return ""

    def _latest_image(self) -> str:
        """读取图片目录中最新的 00_*.jpeg / 00_*.jpg 文件（按文件名倒序 = 时间戳倒序）。

        无图返回 ""（轮询中间态：capture_task_card 等待新图期间目录尚无
        新图属正常，非错误），选择器本体为 vision.image_selector 唯一实现。
        """
        latest = latest_capture_image(self._image_dir)
        return str(latest) if latest is not None else ""
