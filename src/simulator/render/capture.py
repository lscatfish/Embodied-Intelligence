"""CAPTURE 出图服务（#923 / ADR 0025：vision/panel 的外部 deep module）。

`CaptureService` 把「构造渲染快照 → 调 renderer 出图」编排为一个深模块：依赖
全部构造注入（世界、渲染状态、相机、renderer adapter），不创建具体 adapter、
不做后端选择（启动期选择归 runner/组合根，PR-C）。调用方（vision_server 的
CAPTURE、面板 frame.jpeg）只碰 `render()/render_jpeg()`，不接触快照构造细节——
每次出图原子生成新的不可变 RenderSnapshot（请求开始时刻的世界），渲染期间世界
继续运行（ADR 0025 决策 4）。

生命周期：`prepare()` 构造首份快照并调 `renderer.prepare(snapshot)`（浏览器拉起/
着色器预热等，在 simulator 对外就绪前完成）；`close()` 幂等委托 renderer。
"""

from __future__ import annotations

import numpy as np

from simulator.render.camera import VirtualCamera
from simulator.render.renderer import SceneRenderer
from simulator.render.state import RenderState
from simulator.world.world import SimWorld


class CaptureService:
    """CAPTURE 出图服务（世界 + 渲染状态 + 相机 + adapter 的编排层）。"""

    def __init__(self, world: SimWorld, state: RenderState, camera: VirtualCamera, renderer: SceneRenderer) -> None:
        self._world = world
        self._state = state
        self._camera = camera
        self._renderer = renderer

    def prepare(self) -> None:
        """渲染后端初始化与预热（构造首份快照喂 renderer.prepare，错误原样抛出）。

        simulator 对外就绪的硬条件（ADR 0025 决策 3）：正式 CAPTURE 不承担冷启动
        成本——浏览器/着色器/加速结构在此就绪。
        """
        self._renderer.prepare(self._state.snapshot(self._world, self._camera))

    def render(self) -> np.ndarray:
        """渲染当前世界一帧（每次构造新快照），返回 BGR uint8 图像。"""
        return self._renderer.render(self._state.snapshot(self._world, self._camera))

    def render_jpeg(self) -> bytes:
        """渲染当前世界一帧并编码 JPEG（每次构造新快照）。"""
        return self._renderer.render_jpeg(self._state.snapshot(self._world, self._camera))

    def close(self) -> None:
        """关闭底层 adapter（幂等委托 renderer.close）。"""
        self._renderer.close()
