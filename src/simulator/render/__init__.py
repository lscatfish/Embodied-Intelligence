"""渲染子包（issue #527 / #752）：腕部虚拟相机（camera）+ 渲染入口抽象/照片命名
（renderer）。渲染唯一实现 = WebGlRenderer（render/webgl/ 子包，WebGL 渲染统一）。
"""

from simulator.render.renderer import SceneRenderer, capture_filename

__all__ = ["SceneRenderer", "capture_filename"]
