# SPDX-License-Identifier: Apache-2.0
"""渲染入口抽象与照片命名（issue #404 / #752；#923 / ADR 0025 改接口）。

`SceneRenderer` 是 CAPTURE 渲染 seam（ADR 0025 决策 1）：OptiX 与 WebGL 是两个
可替换 adapter；接口吃不可变 `RenderSnapshot`（一帧的全部输入，环境光/腕部光/
材质/畸变参数都在快照里）——**adapter 不持有渲染参数状态**，也不提供任何
set_*() 切换（运行态唯一持有者 = `render/state.py` 的 RenderState）。

生命周期约定：`prepare(snapshot)` 在 simulator 对外就绪前调用（adapter 做资源
初始化与预热——如 WebGL 启动浏览器并完成着色器编译，错误原样抛出不降级）；
`render(snapshot)` 渲一帧返回 BGR uint8；`render_jpeg(snapshot)` 默认 render 后
cv2 编码（直接出 JPEG 的管线如 WebGL 整体覆盖）；`close()` 幂等释放外部资源
（阻塞式清理，事件循环线程调用须包 asyncio.to_thread）。

`capture_filename` 真机照片命名（src/ 侧唯一实现）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

import cv2
import numpy as np

from simulator.render.snapshot import RenderSnapshot
from simulator.world.errors import SimulatorError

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
    """渲染入口抽象（WebGL/OptiX adapter 接口，#923 / ADR 0025）。

    实现约定：render 返回 BGR uint8 np.ndarray；render_jpeg 默认 render 后 cv2
    编码，直接出 JPEG 的管线（如 WebGL 的 WebGLRenderer）可整体覆盖 render_jpeg；
    prepare 在对外就绪前完成资源初始化与预热（默认空操作，有资源 adapter 覆盖，
    失败原样抛出——「后端故障必须显式失败」，ADR 0025）；close 幂等释放外部
    资源。渲染参数（光照/腕部光/材质/畸变）一律从 snapshot 取，本抽象不定义
    任何状态属性或 setter（旧 lighting/wrist_light/materials/distortion 属性及
    set_*() 已随 RenderState 收口删除，#923）。
    """

    def prepare(self, snapshot: RenderSnapshot) -> None:
        """资源初始化与预热（simulator 对外就绪前调用一次；默认空操作）。

        adapter 被判可用后的初始化/预热/出图失败属于后端故障，必须原样抛出，
        不得伪装成能力不可用降级（ADR 0025 决策 2）。
        """

    @abstractmethod
    def render(self, snapshot: RenderSnapshot) -> np.ndarray:
        """渲染快照一帧，返回 BGR uint8 图像。"""

    def render_jpeg(self, snapshot: RenderSnapshot) -> bytes:
        """渲染并编码为 JPEG 字节流。"""
        ok, buffer = cv2.imencode(".jpg", self.render(snapshot), list(_JPEG_ENCODE_PARAMS))
        if not ok:
            raise SimulatorError("JPEG 编码失败")
        return bytes(buffer)

    def close(self) -> None:
        """释放渲染器持有的外部资源（默认空操作：无资源实现不必覆盖；幂等）。"""
