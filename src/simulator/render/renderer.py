"""渲染入口抽象与照片命名（issue #404 / #752）。

PinholeRenderer 已随 WebGL 渲染统一删除（issue #752）：渲染唯一实现 = WebGLRenderer
（render/webgl/renderer.py），经 headless Edge（web/static/scene/ 场景模块）出图。
本模块保留 `SceneRenderer` 抽象（render 返回 BGR uint8 / render_jpeg 默认 render 后
cv2 编码，直接出 JPEG 的 WebGL 管线整体覆盖）与 `capture_filename` 真机命名。

六色 BGR 常量已随 PinholeRenderer 删除——颜色单一来源迁至 web/static/scene/
entities.js（JS 场景侧，面板与出图共用，对齐 vision/opencv/detector.py
DEFAULT_THRESHOLDS 色域中段；消灭「两份常量注释转 hex 对齐」）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

import cv2
import numpy as np

from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld

# JPEG 编码参数（与真机 .jpeg 出图一致）
_JPEG_ENCODE_PARAMS = (cv2.IMWRITE_JPEG_QUALITY, 95)


def capture_filename(now: datetime | None = None) -> str:
    """真机同款照片命名 00_YYYYMMDDhhmmssXXXX.jpeg（XXXX = 微秒高 4 位）。

    src/ 侧唯一实现（tools/vm_smoke_server 的同名逻辑在 tools/，src/ 禁止 import），
    供视觉 TCP 存图复用。
    """
    now = now or datetime.now()
    return f"00_{now:%Y%m%d%H%M%S}{now.microsecond // 100:04d}.jpeg"


class SceneRenderer(ABC):
    """渲染入口抽象（WebGL 出图实现接口）。

    实现约定：render 返回 BGR uint8 np.ndarray；render_jpeg 默认 render 后 cv2 编码，
    直接出 JPEG 的管线（如 WebGL 的 WebGLRenderer）可整体覆盖 render_jpeg；持有外部
    资源（headless 浏览器等）的实现覆盖 close（阻塞式清理，事件循环线程调用须包
    asyncio.to_thread），默认无资源需释放。
    """

    @abstractmethod
    def render(self, world: SimWorld) -> np.ndarray:
        """渲染当前世界一帧，返回 BGR uint8 图像。"""

    def render_jpeg(self, world: SimWorld) -> bytes:
        """渲染并编码为 JPEG 字节流。"""
        ok, buffer = cv2.imencode(".jpg", self.render(world), list(_JPEG_ENCODE_PARAMS))
        if not ok:
            raise SimulatorError("JPEG 编码失败")
        return bytes(buffer)

    def close(self) -> None:
        """释放渲染器持有的外部资源（默认空操作：无资源实现不必覆盖）。"""
