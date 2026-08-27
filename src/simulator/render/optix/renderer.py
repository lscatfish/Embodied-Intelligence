"""OptiX 出图渲染器（#925 / ADR 0025）：native wheel 的 SceneRenderer adapter。

`OptixRenderer` 把 PR-B sidecar wheel（`simulator_optix.NativeRenderer`）适配到
CAPTURE 渲染 seam：构造只解析命名档（四档白名单在 wheel profiles 与
simulator.yaml `render.optix.profile` 同源）；快照 → native 描述全部经
`render/optix/params.py` 纯值转换（唯一映射点，测试同源）。

生命周期（与 WebGLRenderer 同约）：

- `prepare(snapshot)`：静态场景（网格基元 + 材质目录）native prepare + 同一
  snapshot 预热一帧（丢弃，保住首次正式 CAPTURE 的 200ms 红线，ADR 0025 决策 3）；
- `render(snapshot)`：逐帧描述 native render，只返回 BGR uint8 ndarray
  （render_jpeg 沿用基类 OpenCV 编码——JPEG 不进 200ms native 红线）；
- `close()`：幂等关闭 native 实例（CUDA/OptiX 资源释放）。

材质切换的即时生效：native 材质烘焙在 prepare 的 SBT 里，`render` 每帧比对
快照激活材质——档案变化时自动重跑 prepare（native prepare 可重复调用，重建
唯一网格 GAS ~百毫秒量级，面板切换材质是低频操作；光照档切换是逐帧参数、无需
重建）。RenderSnapshot.distortion 不在 native 管线内（GLSL 畸变后处理归
WebGL 链路；OptiX 畸变对拍归 PR-D）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from simulator.render.renderer import SceneRenderer

if TYPE_CHECKING:
    from simulator.render.snapshot import RenderSnapshot


class OptixRenderer(SceneRenderer):
    """OptiX 出图渲染器（构造即创建 CUDA/OptiX 上下文；约 200ms 冷启动）。"""

    def __init__(self, profile: str = "quality") -> None:
        # 懒导入：未装 optix extra 的环境 import 本模块不触发 wheel 依赖
        from simulator_optix import NativeRenderer

        self._profile_name = profile
        self._native = NativeRenderer(profile)
        self._prepared_materials: dict[str, object] | None = None

    @property
    def profile_name(self) -> str:
        """命名渲染档 id（performance/balanced/quality/reference）。"""
        return self._profile_name

    def prepare(self, snapshot: RenderSnapshot) -> None:
        """静态场景 native prepare + 同一 snapshot 预热一帧（错误原样抛出）。"""
        from simulator.render.optix.params import frame_desc_from_snapshot, static_scene_desc_from_snapshot

        self._native.prepare(static_scene_desc_from_snapshot(snapshot))
        self._native.render_frame(frame_desc_from_snapshot(snapshot))  # 预热帧丢弃
        self._prepared_materials = dict(snapshot.materials)

    def render(self, snapshot: RenderSnapshot) -> np.ndarray:
        """渲染快照一帧，返回 BGR uint8 图像（native 直出 BGR，无通道交换）。"""
        from simulator.render.optix.params import frame_desc_from_snapshot

        if self._prepared_materials is None:
            raise RuntimeError("OptixRenderer 必须先 prepare（启动期经 select_capture_renderer/ CaptureService 预热）")
        if self._prepared_materials != dict(snapshot.materials):
            # 激活材质变化：SBT 需重建（见类 docstring「材质切换的即时生效」）
            self.prepare(snapshot)
        return self._native.render_frame(frame_desc_from_snapshot(snapshot)).image

    def close(self) -> None:
        """幂等关闭 native 实例（CUDA/OptiX 资源；close 后再用由 native 报错）。"""
        self._native.close()
