"""WebGL 出图渲染子包（issue #752）：WebGlRenderer（renderer.py）经常驻 headless
Edge（browser.py）向出图页要图；出图请求契约单一来源在 protocol.py（CapturePayload
+ view_matrix 组装）。公开面仅 WebGlRenderer，内部实现不对外。
"""

from simulator.render.webgl.renderer import WebGlRenderer

__all__ = ["WebGlRenderer"]
