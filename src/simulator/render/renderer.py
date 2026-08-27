# SPDX-License-Identifier: Apache-2.0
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
    asyncio.to_thread），默认无资源需释放。双光源模型（#795）：lighting 为当前
    环境光档预设 id（预设表唯一数据源在 JS 侧 lights.js）、wrist_light 为腕部光
    开关（DO_00 协议为源，与环境光档正交），无光影能力实现恒 None（本抽象默认），
    set_lighting / set_wrist_light 默认空操作；WebGLRenderer 覆盖四者。表面材质
    （#752 PR-3）：materials 为当前 {surface: 材质档案名} 映射（档案参数唯一数据源
    在仓库根 simulator_materials/*.json，经 JS 静态路由消费），无材质能力实现恒
    None，set_materials 默认空操作；WebGLRenderer 覆盖二者。镜头畸变（#795）：
    distortion 为当前五系数（GLSL 后处理与 project_camera 同一数学模型），无畸变
    能力实现恒 None，set_distortion 默认空操作；WebGLRenderer 覆盖二者。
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

    @property
    def lighting(self) -> str | None:
        """当前环境光档预设 id（#795 双光源模型）；无光影能力的实现恒 None。

        面板 API 与视图载荷（web/app.py）经本属性读当前预设；实现覆盖时返回真实
        状态（如 WebGLRenderer 返回构造/切换后的预设）。
        """
        return None

    def set_lighting(self, preset: str | None) -> None:
        """切换环境光档预设 id（#795）；无光影能力实现的默认空操作。

        预设合法性由具体实现的 JS 侧 lights.js 校验（未知 id 在下次出图时抛错），
        本抽象不校验、不复制预设清单。只动环境光层，腕部光不受影响。
        """
        del preset

    @property
    def wrist_light(self) -> bool | None:
        """当前腕部光开关（#795 双光源模型：DO_00 协议为源）；无光影能力实现恒 None。"""
        return None

    def set_wrist_light(self, on: bool | None) -> None:
        """切换腕部光开关（#795）；无光影能力实现的默认空操作。

        唯一写入源 = DO_00 协议链路（runner 的 on_light_change 回调），与环境光档
        正交。注入替身（如 render_testkit.FakeJpegRenderer）无需覆盖——走本空操作。
        """
        del on

    @property
    def distortion(self) -> tuple[float, float, float, float, float] | None:
        """当前镜头畸变五系数（k1,k2,p1,p2,k3；#795）；无畸变能力实现恒 None。

        面板 API（/api/camera/distortion）经本属性读当前系数；WebGLRenderer 返回
        camera.distortion 真值。
        """
        return None

    def set_distortion(self, coeffs: tuple[float, float, float, float, float]) -> None:
        """切换镜头畸变系数（#795）；无畸变能力实现的默认空操作。"""
        del coeffs

    @property
    def materials(self) -> dict[str, str] | None:
        """当前表面材质映射 {surface: 材质档案名}（#752 PR-3）；无材质能力实现恒 None。

        面板 API 与视图载荷（web/app.py）经本属性读当前映射；实现覆盖时返回真实
        状态（如 WebGLRenderer 返回构造/切换后的映射）。
        """
        return None

    def set_materials(self, materials: dict[str, str] | None) -> None:
        """切换表面材质映射（#752 PR-3）；无材质能力实现的默认空操作。

        档案合法性由 JS 侧 scene/materials.js 在应用时校验（坏档案在下次出图时
        抛错），本抽象不校验、不复制档案。
        """
        del materials

    def close(self) -> None:
        """释放渲染器持有的外部资源（默认空操作：无资源实现不必覆盖）。"""
