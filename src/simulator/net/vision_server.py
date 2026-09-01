# SPDX-License-Identifier: Apache-2.0
"""仿真视觉 TCP 服务端（issue #406，CRLF 分隔 ASCII，一问一答）。

与 src/embodied_agent/vision/vm/client.py 的 VmClient 全协议兼容（TcpLineClient
CRLF 变体）：每条请求一行以 CRLF 结尾，响应一行以 CRLF 结尾。

命令集（对齐真机协议 V2.0，见 docs/VisionMaster_TCP视觉接口协议.md）：

- ``CAPTURE``：调 ``CaptureService.render_jpeg``（快照由服务内深模块原子组装，
  按当前法兰位姿渲染一帧，#923/ADR 0025）以 ``capture_filename()`` 真机命名
  （00_YYYYMMDDhhmmssXXXX.jpeg）写入 image_dir，回 ``SUCCESS;0;CAPTURE;``。
  目录管理对齐真机：只保留最新 ``max_images``（默认 50）张，超出删最旧。
- ``PING``：真机没有 PING 命令，按协议 4.3 回 ``ERROR;0;PING;``——VmClient
  探活约定"收到非空响应即在线"，ERROR 回执即为探活成功。
- 其他命令（含 RED/GREEN 等颜色检测命令）一律 ``ERROR;0;<CMD>;``：视觉只走
  OpenCV 链路（本地检测像素），不实现 VM BRANCH 颜色协议（地图共识）。

故障注入：构造参数 ``capture_fail=True`` 时 CAPTURE 不写图、回
``FAILED;0;CAPTURE;``（对齐 tools/vm_smoke_server 的同名能力）。

并发模型：多客户端各自一问一答；CAPTURE 渲染放**线程池**（`asyncio.to_thread`，
issue #752 修正）——WebGL 渲染的 `render_jpeg` 是阻塞等待 headless 浏览器出图，
且出图页刷新任务卡贴图需访问面板 API（capture.html 由面板托管、同源 fetch）；
若在事件循环线程直接调用，事件循环被阻塞、面板无法响应浏览器，出图页任务卡
fetch 挂起 → 整帧超时。to_thread 让事件循环保持可调度（与面板 /api/frame.jpeg
的 to_thread 同一模式）。协议语义不变：CAPTURE 仍是同步一问一答，渲染期间其他
客户端的响应最多晚一帧（与真机拍照阻塞一致）。本服务是薄 TCP adapter：不构造
快照、相机或 renderer（渲染编排归注入的 CaptureService，#923）。

与 tools/vm_smoke_server 的差异：那是离线联调替身（图池轮换出旧图）；本服务
出的是当前世界状态的真渲染图，是 sim 分支端到端联调的视觉源头。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path

from simulator.net.ascii_sanitize import sanitize_command_echo
from simulator.render.capture import CaptureService
from simulator.render.renderer import capture_filename

logger = logging.getLogger(__name__)

# 图片目录保留上限（对齐真机 VM 侧的保存上限，与 tools/vm_smoke_server 一致）
MAX_CAPTURE_IMAGES = 50
# Windows 上 datetime.now() 分辨率约 15.6ms，连拍同刻会撞名；撞名时按该步长后推
_FILENAME_COLLISION_STEP = timedelta(microseconds=100)


class SimVisionTcpServer:
    """仿真视觉 TCP 服务端（asyncio，一问一答）。

    start()/close() 或 async with 管理生命周期；port=0 时由系统分配端口，
    start 后经 port 属性读取实际端口。
    """

    def __init__(
        self,
        capture: CaptureService,
        image_dir: str | Path,
        host: str = "0.0.0.0",
        port: int = 8000,
        capture_fail: bool = False,
        *,
        max_images: int = MAX_CAPTURE_IMAGES,
    ) -> None:
        if max_images < 1:
            raise ValueError(f"max_images 必须为正: {max_images}")
        self._capture_service = capture
        self._image_dir = Path(image_dir)
        self._host = host
        self._port = port
        self._capture_fail = capture_fail
        self._max_images = max_images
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
        logger.info("仿真视觉 TCP 服务监听 %s:%d（image_dir=%s）", self._host, self.port, self._image_dir)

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

    async def __aenter__(self) -> SimVisionTcpServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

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
                    writer.write(b"ERROR;0;LONG_LINE;\r\n")
                    await writer.drain()
                    break
                if not raw:
                    break
                line = raw.decode("ascii", errors="replace").rstrip("\r\n")
                response = await self._handle_command(line)
                logger.debug("%s -> %s", line, response.strip())
                writer.write(response.encode("ascii"))
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            writer.close()

    # ---------- 命令分发 ----------

    async def _handle_command(self, line: str) -> str:
        """一问一答分发；返回含 CRLF 结尾的完整响应报文。"""
        cmd = line.strip().upper()
        if cmd == "CAPTURE":
            return await self._capture()
        # PING / 颜色命令 / 一切未知命令：协议 4.3 非法命令回执
        return f"ERROR;0;{sanitize_command_echo(line)};\r\n"

    async def _capture(self) -> str:
        """CAPTURE：渲染当前世界一帧写 image_dir，维护保存上限，回成功回执。

        渲染放线程池（asyncio.to_thread，issue #752）：WebGL render_jpeg 阻塞等待
        headless 浏览器，且出图页刷新任务卡贴图需访问面板 API——事件循环线程直接
        调用会阻塞面板响应而超时（详见模块 docstring）。协议/回执语义不变。
        """
        if self._capture_fail:
            return "FAILED;0;CAPTURE;\r\n"
        try:
            jpeg = await asyncio.to_thread(self._capture_service.render_jpeg)
        except Exception:
            # 渲染后端故障按协议回 FAILED（与 capture_fail 注入口径一致；ADR 0025
            # 决策 2 不降级出图）：完整记录栈、连接保持，不令异常逃逸裸断（issue #1104）
            logger.exception("CAPTURE 渲染失败，回 FAILED 回执")
            return "FAILED;0;CAPTURE;\r\n"
        path = self._write_image(jpeg)
        logger.debug("CAPTURE -> %s", path)
        return "SUCCESS;0;CAPTURE;\r\n"

    # ---------- 存图 ----------

    def _write_image(self, jpeg: bytes) -> Path:
        """按真机命名写一张图（撞名后推 100µs 再试），并删最旧维持保存上限。"""
        self._image_dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        path = self._image_dir / capture_filename(now)
        while path.exists():
            now += _FILENAME_COLLISION_STEP
            path = self._image_dir / capture_filename(now)
        path.write_bytes(jpeg)
        images = sorted(
            [*self._image_dir.glob("00_*.jpeg"), *self._image_dir.glob("00_*.jpg")],
            key=lambda p: p.name,
        )
        for old in images[: max(0, len(images) - self._max_images)]:
            old.unlink()
        return path


def create_vision_server(
    capture: CaptureService,
    image_dir: str | Path,
    host: str,
    port: int,
    capture_fail: bool = False,
    *,
    max_images: int = MAX_CAPTURE_IMAGES,
) -> SimVisionTcpServer:
    """构造仿真视觉 TCP 服务端。CAPTURE 出图服务（CaptureService）由调用方构造
    注入（本服务不建世界/相机/renderer，#923 薄 adapter）。

    capture_fail：故障注入，True 时 CAPTURE 不写图、回 FAILED（对齐冒烟服务）。
    max_images：image_dir 保存上限（默认 50，对齐真机），超出删最旧。
    """
    return SimVisionTcpServer(capture, image_dir, host, port, capture_fail, max_images=max_images)
