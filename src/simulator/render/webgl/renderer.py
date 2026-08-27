# SPDX-License-Identifier: Apache-2.0
"""WebGL 出图渲染器（issue #752）：对外的渲染器实现，经 CDP 向出图页要图。

WebGLRenderer(SceneRenderer) 是 WebGL 渲染统一后的唯一实现（PinholeRenderer 已随
切换 PR 删除）。投影数学单一来源保留在 render/camera.py：render_jpeg 用
view_from_toolhead 组装 view_matrix、fx/fy/cx/cy 从 VirtualCamera 直传，JS 侧只
消费矩阵（web/static/scene/ 是面板与出图页共用的场景模块）。headless 浏览器
**懒启动**（首次 render 时 start()），浏览器生命周期由 HeadlessBrowser 持有。

镜头畸变（#795）：非零畸变经出图页 GLSL 后处理 pass 应用（先渲染无畸变离屏图，
再按 OpenCV 五系数逐像素扭曲采样，scene/distortion.js；GLSL 与 project_camera
同一数学模型，webgl 语义测试对拍锁定）。全零畸变走直通路径零开销。
"""

from __future__ import annotations

from collections.abc import Callable

import cv2
import numpy as np

from simulator.render.camera import VirtualCamera, validate_distortion
from simulator.render.renderer import SceneRenderer
from simulator.render.webgl.browser import HeadlessBrowser
from simulator.render.webgl.protocol import CapturePayload, view_matrix_from_camera_view
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld

# 出图超时默认值（毫秒）：光栅 10s 沿用既有口径；路径追踪首帧含着色器异步编译
# （实测 ~10s/变体，首帧还会预热腕部光开/关两个变体）+ 采样累积（RTX 5060
# Laptop ~155ms/采样 @ 3072×2048），给 120s 上限
_CAPTURE_TIMEOUT_RASTER_MS = 10_000
_CAPTURE_TIMEOUT_PATHTRACE_MS = 120_000


class WebGLRenderer(SceneRenderer):
    """WebGL 出图渲染器：经常驻 headless Edge（HeadlessBrowser）向出图页要图。

    构造参数 camera（VirtualCamera，内参/外参单一来源）与 page_url 回调（headless
    出图页 URL 依赖面板端口，懒求值，见 HeadlessBrowser）。畸变随 camera.distortion
    全量直传出图页（#795 GLSL 后处理），运行时可经 set_distortion 切换。lighting
    为环境光档预设 id（#795 双光源模型，预设表在 scene/lights.js），运行时可经
    set_lighting 切换；wrist_light 为腕部光开关（DO_00 协议为源，与环境光档正交），
    运行时可经 set_wrist_light 切换；materials 为表面材质映射 {surface: 材质档案名}
    （#752 PR-3，档案唯一数据源在仓库根 simulator_materials/*.json），运行时
    可经 set_materials 切换。
    """

    def __init__(
        self,
        camera: VirtualCamera,
        page_url: Callable[[], str],
        lighting: str | None = None,
        wrist_light: bool | None = None,
        materials: dict[str, str] | None = None,
        engine: str | None = None,
        pt_samples: int | None = None,
        capture_timeout_ms: int | None = None,
    ) -> None:
        self.camera = camera
        self._lighting = lighting
        self._wrist_light = wrist_light
        self._materials = materials
        self._engine = engine
        self._pt_samples = pt_samples
        # 出图超时：显式传 > 按引擎取默认（路径追踪含着色器编译预热，上限更宽）
        timeout_ms = capture_timeout_ms
        if timeout_ms is None:
            timeout_ms = _CAPTURE_TIMEOUT_PATHTRACE_MS if engine == "pathtrace" else _CAPTURE_TIMEOUT_RASTER_MS
        self._browser = HeadlessBrowser(page_url, timeout_ms=timeout_ms)

    @property
    def lighting(self) -> str | None:
        """当前环境光档预设 id（构造值或 set_lighting 切换后的值；#795 双光源）。

        面板 API/视图载荷（web/app.py）经本属性读当前预设；预设表唯一数据源在
        JS 侧 lights.js，Python 只存 id 不复制参数。环境光档与腕部光正交——
        DO_00 协议联动只写 wrist_light，不经本属性。
        """
        return self._lighting

    def set_lighting(self, preset: str | None) -> None:
        """切换环境光档预设（预设合法性由 JS 侧 lights.js 校验，未知 id 在下次
        出图时抛错——预设表唯一数据源在 JS，Python 不复制清单）。只动环境光层，
        腕部光开关不受影响。"""
        self._lighting = preset

    @property
    def wrist_light(self) -> bool | None:
        """当前腕部光开关（构造值或 set_wrist_light 切换后的值；#795 双光源）。

        唯一写入源 = DO_00 协议链路（runner 的 on_light_change 回调；面板/环境档
        切换不写）。面板视图载荷（web/app.py）经本属性读当前开关供 3D 观察窗同步。
        """
        return self._wrist_light

    def set_wrist_light(self, on: bool | None) -> None:
        """切换腕部光开关（与环境光档正交，只动腕部光层）。"""
        self._wrist_light = on

    @property
    def distortion(self) -> tuple[float, float, float, float, float]:
        """当前镜头畸变五系数（k1,k2,p1,p2,k3；值即 camera.distortion，#795）。

        面板 API（web/app.py /api/camera/distortion）经本属性读当前系数；GLSL
        后处理与 project_camera 共用这组系数（同一数学模型）。
        """
        return self.camera.distortion

    def set_distortion(self, coeffs: tuple[float, float, float, float, float]) -> None:
        """切换镜头畸变系数（运行时生效，下次出图经 CapturePayload.distortion 全量
        直传出图页）。长度校验单一来源 = camera.validate_distortion（ValueError）。"""
        self.camera.distortion = validate_distortion(coeffs)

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
            wrist_light=self._wrist_light,
            materials=self._materials,
            distortion=self.camera.distortion,
            engine=self._engine,
            pt_samples=self._pt_samples,
        )
        return self._browser.capture(payload)

    def close(self) -> None:
        """关闭底层 headless 浏览器（幂等；runner finally 清理链尾部调用）。"""
        self._browser.close()
