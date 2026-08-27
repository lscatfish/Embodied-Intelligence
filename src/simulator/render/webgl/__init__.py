# SPDX-License-Identifier: Apache-2.0
"""WebGL 出图渲染子包（issue #752）：WebGLRenderer（renderer.py）经常驻 headless
Edge（browser.py）向出图页要图；出图请求契约单一来源在 protocol.py（CapturePayload
+ view_matrix 组装）。公开面仅 WebGLRenderer（simulator.render.webgl.renderer 全路径
导入），内部实现不对外。
"""
