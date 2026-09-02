# SPDX-License-Identifier: Apache-2.0
"""WebGL 出图渲染子包（issue #752）：WebGLRenderer（renderer.py）经常驻 headless
Edge（browser.py）向出图页要图；出图请求契约单一来源在 protocol.py（CapturePayload
+ CardTextureRef 纹理引用 + CardTextureUpdate 增量像素——#960 任务卡内容随快照
下发，渲染途中零网络请求）。公开面仅 WebGLRenderer（simulator.render.webgl.renderer
全路径导入），内部实现不对外。
"""
