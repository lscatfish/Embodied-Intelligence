"""WebGL 出图渲染器（issue #752；#923 / ADR 0025 改造）：经 CDP 向出图页要图。

WebGLRenderer(SceneRenderer) 是 WebGL 渲染统一后的唯一实现（PinholeRenderer 已随
切换 PR 删除）。#923 起渲染参数（光照/腕部光/材质/畸变/相机）一律从
`RenderSnapshot` 取（CapturePayload.from_snapshot 组装）——本类不持有任何渲染
参数状态；构造只剩 page_url 回调、引擎模式、采样数与超时。

生命周期（ADR 0025）：`prepare(snapshot)` 启动 headless 浏览器并按目标模式完成
一次预热出图（光栅首帧 / 路径追踪着色器编译 + 腕部光开·关双变体），错误原样
抛出（后端故障必须显式失败）；`render(snapshot)` / `render_jpeg(snapshot)` 出图；
`close()` 幂等关浏览器。投影数学单一来源保留在 render/camera.py。
"""

from __future__ import annotations

from collections.abc import Callable

import cv2
import numpy as np

from simulator.render.renderer import SceneRenderer
from simulator.render.snapshot import RenderSnapshot
from simulator.render.webgl.browser import HeadlessBrowser
from simulator.render.webgl.protocol import CapturePayload
from simulator.world.errors import SimulatorError

# 出图超时默认值（毫秒）：光栅 10s 沿用既有口径；路径追踪首帧含着色器异步编译
# （实测 ~10s/变体，首帧还会预热腕部光开/关两个变体）+ 采样累积（RTX 5060
# Laptop ~155ms/采样 @ 3072×2048），给 120s 上限
_CAPTURE_TIMEOUT_RASTER_MS = 10_000
_CAPTURE_TIMEOUT_PATHTRACE_MS = 120_000


class WebGLRenderer(SceneRenderer):
    """WebGL 出图渲染器：经常驻 headless Edge（HeadlessBrowser）向出图页要图。

    构造参数 page_url 为回调（headless 出图页 URL 依赖面板端口，懒求值，见
    HeadlessBrowser）；engine/pt_samples 为 WebGL 引擎模式与采样数（render.webgl
    配置经 runner 注入）；capture_timeout_ms 缺省按引擎分档。分辨率/内参/光照/
    材质/畸变每帧从 RenderSnapshot 直传（相机帧由 CaptureService 的 VirtualCamera
    组装），本类零渲染参数状态（#923）。
    """

    def __init__(
        self,
        page_url: Callable[[], str],
        engine: str | None = None,
        pt_samples: int | None = None,
        capture_timeout_ms: int | None = None,
    ) -> None:
        self._engine = engine
        self._pt_samples = pt_samples
        # 出图超时：显式传 > 按引擎取默认（路径追踪含着色器编译预热，上限更宽）
        timeout_ms = capture_timeout_ms
        if timeout_ms is None:
            timeout_ms = _CAPTURE_TIMEOUT_PATHTRACE_MS if engine == "pathtrace" else _CAPTURE_TIMEOUT_RASTER_MS
        self._browser = HeadlessBrowser(page_url, timeout_ms=timeout_ms)

    def prepare(self, snapshot: RenderSnapshot) -> None:
        """启动 headless 浏览器并完成一次目标模式预热出图（错误原样抛出，#923）。

        simulator 对外就绪的硬条件（ADR 0025 决策 3）：正式 CAPTURE 不承担冷启动
        成本——浏览器拉起、出图页场景构建、着色器编译（路径追踪含腕部光双变体）
        都在此完成；预热帧丢弃，只保留编译好的程序缓存。
        """
        self._browser.start()
        self.render_jpeg(snapshot)

    def render(self, snapshot: RenderSnapshot) -> np.ndarray:
        """渲染快照一帧，返回 BGR uint8 图像（capture → cv2.imdecode）。"""
        jpeg = self.render_jpeg(snapshot)
        decoded = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if decoded is None:
            raise SimulatorError("WebGL 出图字节无法解码为图像")
        return decoded

    def render_jpeg(self, snapshot: RenderSnapshot) -> bytes:
        """渲染快照并返回 JPEG 字节流（整体覆盖 SceneRenderer 默认路径：直接取
        JS 侧 canvas.toBlob('image/jpeg', 0.95) 字节，不经过 cv2 编码）。

        内部：懒启动浏览器（幂等——prepare 已启动则零开销，ADR 0025 生产链路
        恒先 prepare；此兜底保证不经 runner 的直接调用也能出图）→ 组装
        CapturePayload（from_snapshot，快照字段全量直传）→ browser.capture。
        """
        self._browser.start()
        payload = CapturePayload.from_snapshot(snapshot, self._engine, self._pt_samples)
        return self._browser.capture(payload)

    def close(self) -> None:
        """关闭底层 headless 浏览器（幂等；runner finally 清理链尾部调用）。"""
        self._browser.close()
