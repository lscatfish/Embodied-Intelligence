"""WebGL 出图渲染器（issue #752）：对外的渲染器实现，经 CDP 向出图页要图。

WebGLRenderer(SceneRenderer) 是 WebGL 渲染统一后的唯一实现（PinholeRenderer 已随
切换 PR 删除）。投影数学单一来源保留在 render/camera.py：render_jpeg 用
view_from_toolhead 组装 view_matrix、fx/fy/cx/cy 从 VirtualCamera 直传，JS 侧只
消费矩阵（web/static/scene/ 是面板与出图页共用的场景模块）。headless 浏览器
**懒启动**（首次 render 时 start()），浏览器生命周期由 HeadlessBrowser 持有。

镜头畸变：WebGL 路径首版**不支持非零畸变**——构造时 `VirtualCamera.distortion !=
NO_DISTORTION` 抛 SimulatorError（禁止静默降级，#752 架构约束）；畸变 shader
后处理留作迷雾项，不本期实现。
"""

from __future__ import annotations

from collections.abc import Callable

import cv2
import numpy as np

from simulator.render.camera import NO_DISTORTION, VirtualCamera
from simulator.render.renderer import SceneRenderer
from simulator.render.webgl.browser import HeadlessBrowser
from simulator.render.webgl.protocol import CapturePayload, view_matrix_from_camera_view
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld


class WebGLRenderer(SceneRenderer):
    """WebGL 出图渲染器：经常驻 headless Edge（HeadlessBrowser）向出图页要图。

    构造参数 camera（VirtualCamera，内参/外参单一来源）与 page_url 回调（headless
    出图页 URL 依赖面板端口，懒求值，见 HeadlessBrowser）。畸变非零 → 构造抛
    SimulatorError（首版不支持，架构约束）。lighting 为光影模式预设 id
    （#752 PR-2，预设表在 scene/lights.js），运行时可经 set_lighting 切换；
    materials 为表面材质映射 {surface: 材质档案名}（#752 PR-3，档案唯一数据源在
    仓库根 simulator_materials/*.json），运行时可经 set_materials 切换。
    """

    def __init__(
        self,
        camera: VirtualCamera,
        page_url: Callable[[], str],
        lighting: str | None = None,
        materials: dict[str, str] | None = None,
    ) -> None:
        if camera.distortion != NO_DISTORTION:
            raise SimulatorError(f"WebGL 渲染首版不支持非零镜头畸变（k1/k2/p1/p2/k3 = {camera.distortion}）")
        self.camera = camera
        self._lighting = lighting
        self._materials = materials
        self._browser = HeadlessBrowser(page_url)

    @property
    def lighting(self) -> str | None:
        """当前光影模式预设 id（构造值或 set_lighting 切换后的值；#752 PR-2）。

        面板 API/视图载荷（web/app.py）经本属性读当前预设；预设表唯一数据源在
        JS 侧 lights.js，Python 只存 id 不复制参数。
        """
        return self._lighting

    def set_lighting(self, preset: str | None) -> None:
        """切换光影模式预设（预设合法性由 JS 侧 lights.js 校验，未知 id 在下次
        出图时抛错——预设表唯一数据源在 JS，Python 不复制清单）。"""
        self._lighting = preset

    @property
    def materials(self) -> dict[str, str] | None:
        """当前表面材质映射 {surface: 材质档案名}（构造值或 set_materials 切换后的值）。

        面板 API/视图载荷（web/app.py）经本属性读当前映射；档案参数唯一数据源在
        仓库根 simulator_materials/*.json（JS 经静态路由消费），Python 只存档案名。
        """
        return self._materials

    def set_materials(self, materials: dict[str, str] | None) -> None:
        """切换表面材质映射（档案合法性由 JS 侧 scene/materials.js 应用时校验，
        坏档案在下次出图时抛错——档案唯一数据源在 JSON 文件，Python 不复制）。"""
        self._materials = materials

    def render(self, world: SimWorld) -> np.ndarray:
        """渲染当前世界一帧，返回 BGR uint8 图像（capture → cv2.imdecode）。"""
        jpeg = self.render_jpeg(world)
        decoded = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None:
            raise SimulatorError("WebGL 出图字节无法解码为图像")
        return decoded

    def render_jpeg(self, world: SimWorld) -> bytes:
        """渲染并返回 JPEG 字节流（整体覆盖 SceneRenderer 默认路径：直接取 JS 侧
        canvas.toBlob('image/jpeg', 0.95) 字节，不经过 cv2 编码）。

        内部：懒启动浏览器 → 组装 CapturePayload（view=world.panel_view() 原样、
        相机=view_from_toolhead 组装 view_matrix 与内参直传）→ browser.capture。
        """
        self._browser.start()
        view = self.camera.view_from_toolhead(world.toolhead)
        payload = CapturePayload(
            view=world.panel_view(),
            width=self.camera.width,
            height=self.camera.height,
            fx=self.camera.fx,
            fy=self.camera.fy,
            cx=self.camera.cx,
            cy=self.camera.cy,
            view_matrix=view_matrix_from_camera_view(view),
            lighting=self._lighting,
            materials=self._materials,
        )
        return self._browser.capture(payload)

    def close(self) -> None:
        """关闭底层 headless 浏览器（幂等；runner finally 清理链尾部调用）。"""
        self._browser.close()
