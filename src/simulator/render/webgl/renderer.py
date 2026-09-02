# SPDX-License-Identifier: Apache-2.0
"""WebGL 出图渲染器（issue #752；#923 / ADR 0025 改造；#960 任务卡纹理增量同步）。

WebGLRenderer(SceneRenderer) 是 WebGL 渲染统一后的唯一实现（PinholeRenderer 已随
切换 PR 删除）。#923 起渲染参数（光照/腕部光/材质/畸变/相机）一律从
`RenderSnapshot` 取（CapturePayload.from_snapshot 组装）——本类不持有任何渲染
参数状态；构造只剩 page_url 回调、引擎模式、采样数与超时。#960 起任务卡内容也从
快照消费：renderer 维护 {slot: fingerprint} 已发送表，只为指纹变化的槽生成
`CardTextureUpdate`（base64 RGB8）随出图请求原子下发——内容不变的帧 updates 为空，
零重复像素传输。

生命周期（ADR 0025）：`prepare(snapshot)` 启动 headless 浏览器并按目标模式完成
一次预热出图（光栅首帧 / 路径追踪着色器编译 + 腕部光开·关双变体），错误原样
抛出（后端故障必须显式失败）；`render(snapshot)` / `render_jpeg(snapshot)` 出图；
`close()` 幂等关浏览器。投影数学单一来源保留在 render/camera.py。
"""

from __future__ import annotations

import base64
import threading
from collections.abc import Callable

import cv2
import numpy as np

from simulator.render.renderer import SceneRenderer
from simulator.render.snapshot import RenderSnapshot
from simulator.render.webgl.browser import HeadlessBrowser
from simulator.render.webgl.protocol import (
    CapturePayload,
    CardTextureRef,
    CardTextureUpdate,
    SurfaceTextureRef,
    SurfaceTextureUpdate,
)
from simulator.world.errors import SimulatorError

# 出图超时默认值（毫秒）：光栅稳态帧 ~50ms，但首帧（prepare 预热）要全量下发
# 表面/任务卡纹理（#955/#956：~19MB 原始字节经 base64 单次 evaluate 传输 +
# 页面解码建 DataTexture，RTX 5060 Laptop 实测首帧 ~11s），10s 口径会在首帧
# 误杀（#989）——raster 放宽到 60s 只覆盖首帧，稳态帧故障仍会在远小于该值的
# 时间被上层发现；路径追踪首帧含着色器异步编译（实测 ~10s/变体，首帧还会预热
# 腕部光开/关两个变体）+ 采样累积（~155ms/采样 @ 3072×2048），给 120s 上限
_CAPTURE_TIMEOUT_RASTER_MS = 60_000
_CAPTURE_TIMEOUT_PATHTRACE_MS = 120_000


class WebGLRenderer(SceneRenderer):
    """WebGL 出图渲染器：经常驻 headless Edge（HeadlessBrowser）向出图页要图。

    构造参数 page_url 为回调（headless 出图页 URL 依赖面板端口，懒求值，见
    HeadlessBrowser）；engine/pt_samples 为 WebGL 引擎模式与采样数（render.webgl
    配置经 runner 注入）；capture_timeout_ms 缺省按引擎分档。分辨率/内参/光照/
    材质/畸变/任务卡纹理每帧从 RenderSnapshot 直传（相机帧由 CaptureService 的
    VirtualCamera 组装），本类零渲染参数状态（#923）；唯一实例态是任务卡纹理
    已发送表 {slot: fingerprint}（#960 增量同步簿记，渲染内容真值仍在快照）。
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
        # 任务卡纹理增量同步（#960）：{slot_index: fingerprint} 已成功下发像素的
        # 槽位表——RLock 串行化「比对指纹 → 生成 updates → capture → 提交指纹」
        # 整个临界区（并发帧交叉时不漏不重）
        self._texture_lock = threading.RLock()
        self._sent_fingerprints: dict[int, str] = {}

    def prepare(self, snapshot: RenderSnapshot) -> None:
        """启动 headless 浏览器并完成一次目标模式预热出图（错误原样抛出，#923）。

        simulator 对外就绪的硬条件（ADR 0025 决策 3）：正式 CAPTURE 不承担冷启动
        成本——浏览器拉起、出图页场景构建、着色器编译（路径追踪含腕部光双变体）
        都在此完成；预热帧丢弃，只保留编译好的程序缓存。已发送表初始为空 →
        预热帧全量下发任务卡纹理（#960）。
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
        CapturePayload（from_snapshot，快照字段全量直传）→ 与浏览器同步任务卡
        纹理（同一临界区内：只为 fingerprint 变化的槽生成 CardTextureUpdate →
        browser.capture(payload, updates) → 成功后提交已发送表；浏览器任务失败
        不提交指纹，下一帧自动重发）→ 返回 JPEG 字节。
        """
        self._browser.start()
        with self._texture_lock:
            payload = CapturePayload.from_snapshot(snapshot, self._engine, self._pt_samples)
            updates: list[CardTextureUpdate | SurfaceTextureUpdate] = []
            for texture in snapshot.card_textures:
                if self._sent_fingerprints.get(texture.slot_index) != texture.fingerprint:
                    updates.append(
                        CardTextureUpdate(
                            ref=CardTextureRef(
                                slot_index=texture.slot_index,
                                width=texture.width,
                                height=texture.height,
                                fingerprint=texture.fingerprint,
                            ),
                            rgb_b64=base64.b64encode(texture.rgb8).decode("ascii"),
                        )
                    )
            for texture in snapshot.surface_textures:
                if self._sent_fingerprints.get(texture.id) != texture.fingerprint:
                    updates.append(
                        SurfaceTextureUpdate(
                            ref=SurfaceTextureRef(
                                id=texture.id,
                                family=texture.family,
                                spec_version=texture.spec_version,
                                map_type=texture.map_type,
                                width=texture.width,
                                height=texture.height,
                                encoding=texture.encoding,
                                color_space=texture.color_space,
                                channels=texture.channels,
                                fingerprint=texture.fingerprint,
                                tile_size_m=texture.tile_size_m,
                            ),
                            bytes_b64=base64.b64encode(texture.bytes).decode("ascii"),
                        )
                    )
            jpeg = self._browser.capture(payload, tuple(updates))
            for update in updates:
                key = update.ref.slot_index if isinstance(update, CardTextureUpdate) else update.ref.id
                self._sent_fingerprints[key] = update.ref.fingerprint
        return jpeg

    def close(self) -> None:
        """关闭底层 headless 浏览器（幂等；runner finally 清理链尾部调用）。"""
        self._browser.close()
