# SPDX-License-Identifier: Apache-2.0
"""simulator 渲染测试共享基建（tests/AGENTS.md「共享替身收敛 testkit」）。

- `FakeJpegRenderer`：只伪造浏览器 I/O 的假渲染器——固定返回指定分辨率 JPEG
  字节。渲染器是服务对象（I/O 编排层），测试替身伪造其 I/O 边界即可，不涉及生产
  数学（不违反「fake 不得复刻生产公式」）。供不关心渲染细节、只测协议/状态链路
  的测试注入（面板 REST 契约、视觉 TCP 协议等），避免它们拉起真实 headless Edge。
- `webgl_available()`：WebGL 语义/集成测试的 skipif 判定（playwright 可 import
  且系统 Edge 存在）。无浏览器/GPU 环境（CI、他机）测试跳过，已在 tests/AGENTS.md
  登记；真机部署机有 Edge（Windows 标配）。
- `start_panel_server()`：起面板服务（静态托管 capture.html + 任务卡 API），供
  WebGL 测试把 headless 出图页指向它（WebGLRenderer.page_url）。
- `start_panel_server_thread()` / `stop_panel_server_thread()`：面板服务线程版
  （#891，module 级共享 fixture 专用）——uvicorn 跑独立线程，生命周期不绑定调用方
  事件循环，装配的 asyncio.run 关闭后面板仍存活（出图页每帧经 /api/cards 拉任务
  卡贴图，raster 渲染依赖面板，pathtrace 程序化场景不依赖）。
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import numpy as np

from simulator.render.renderer import SceneRenderer
from simulator.world.world import SimWorld


class FakeJpegRenderer(SceneRenderer):
    """固定返回指定分辨率 JPEG 的假渲染器（只伪造 I/O，不渲染）。

    构造参数 width/height（默认对齐相机 3072×2048）。render 返回一张纯灰 BGR 图，
    render_jpeg 由基类 render → cv2 编码。用途：协议/状态测试注入（frame.jpeg /
    CAPTURE 落盘链路），渲染内容/颜色语义断言走真实 WebGLRenderer（render/webgl/）。
    """

    def __init__(self, width: int = 3072, height: int = 2048) -> None:
        self.width = width
        self.height = height

    def render(self, world: SimWorld) -> np.ndarray:
        del world
        return np.full((self.height, self.width, 3), 100, dtype=np.uint8)


class LightingRecordingRenderer(FakeJpegRenderer):
    """带双光源状态的假渲染器（只记录预设/开关，不渲染；#795 双光源模型）。

    供光照 API/接线测试注入（test_panel_lighting / test_sim_cli）——记录
    set_lighting 切换的环境光档、set_wrist_light 切换的腕部光开关，渲染仍走
    FakeJpegRenderer（只伪造浏览器 I/O）。语义与 WebGLRenderer 的
    lighting/set_lighting/wrist_light/set_wrist_light 契约一致（预设表唯一数据源
    在 JS 侧 lights.js，替身不校验清单；两层正交，互写不影响）。
    """

    def __init__(
        self,
        width: int = 3072,
        height: int = 2048,
        lighting: str | None = None,
        wrist_light: bool | None = None,
    ) -> None:
        super().__init__(width=width, height=height)
        self._lighting = lighting
        self._wrist_light = wrist_light

    @property
    def lighting(self) -> str | None:
        return self._lighting

    def set_lighting(self, preset: str | None) -> None:
        self._lighting = preset

    @property
    def wrist_light(self) -> bool | None:
        return self._wrist_light

    def set_wrist_light(self, on: bool | None) -> None:
        self._wrist_light = on


class MaterialsRecordingRenderer(FakeJpegRenderer):
    """带表面材质状态的假渲染器（只记录映射，不渲染；#752 PR-3）。

    供材质 API/接线测试注入（test_panel_materials / test_sim_cli）——记录
    set_materials 切换的 {surface: 档案名} 映射、materials 返回当前值，渲染仍走
    FakeJpegRenderer（只伪造浏览器 I/O）。语义与 WebGLRenderer 的
    materials/set_materials 契约一致（档案唯一数据源在 simulator_materials/，
    替身不校验档案）。
    """

    def __init__(self, width: int = 3072, height: int = 2048, materials: dict[str, str] | None = None) -> None:
        super().__init__(width=width, height=height)
        self._materials = materials

    @property
    def materials(self) -> dict[str, str] | None:
        return self._materials

    def set_materials(self, materials: dict[str, str] | None) -> None:
        self._materials = materials


class DistortionRecordingRenderer(FakeJpegRenderer):
    """带镜头畸变状态的假渲染器（只记录五系数，不渲染；#795）。

    供畸变 API/接线测试注入（test_panel_distortion）——记录 set_distortion 切换的
    五系数、distortion 返回当前值，渲染仍走 FakeJpegRenderer（只伪造浏览器 I/O）。
    语义与 WebGLRenderer 的 distortion/set_distortion 契约一致（默认全零 = 无畸变）。
    """

    def __init__(
        self,
        width: int = 3072,
        height: int = 2048,
        distortion: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0),
    ) -> None:
        super().__init__(width=width, height=height)
        self._distortion = distortion

    @property
    def distortion(self) -> tuple[float, float, float, float, float]:
        return self._distortion

    def set_distortion(self, coeffs: tuple[float, float, float, float, float]) -> None:
        self._distortion = tuple(float(c) for c in coeffs)


def webgl_available() -> bool:
    """WebGL 语义/集成测试的 skipif 判定：playwright 可 import 且系统 Edge 存在。

    无浏览器/GPU 环境（CI、他机）测试跳过（守卫条件与依赖资源已在 tests/AGENTS.md
    登记）；真机部署机有 Edge（Windows 标配），playwright channel="msedge" 零下载。
    """
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return _msedge_path() is not None


def _msedge_path() -> str | None:
    candidates: list[str] = []
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env)
        if base:
            candidates.append(str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    return next((p for p in candidates if Path(p).is_file()), None)


async def start_panel_server(world: SimWorld) -> tuple[str, asyncio.Task, object]:
    """起面板服务（随机端口），返回 (panel_url, serve_task, uvicorn.Server)。

    面板静态托管 capture.html + scene/ 模块 + 任务卡 API（/api/cards/{slot}/image）——
    与生产同构：headless 出图页由面板托管、同源取任务卡贴图。WebGL 测试用它做
    page_url。内部渲染器用 FakeJpegRenderer（出图页不调 /api/frame.jpeg）。
    """
    import uvicorn

    from simulator.web.app import create_panel_app

    app = create_panel_app(world, FakeJpegRenderer(width=768, height=512))
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(250):  # 最多等 5s 进入服务态
        if server.started:
            break
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    return f"http://127.0.0.1:{port}", task, server


async def stop_panel_server(serve_task: asyncio.Task, server: object) -> None:
    """关面板服务（对应 start_panel_server 的清理）。"""
    import uvicorn

    server.should_exit = True  # type: ignore[attr-defined]
    await asyncio.gather(serve_task, return_exceptions=True)
    del uvicorn


def start_panel_server_thread(world: SimWorld) -> tuple[str, object, threading.Thread]:
    """面板服务线程版（module 级共享 fixture 专用，#891）：uvicorn 跑在独立线程。

    async 版（start_panel_server）的 serve_task 绑装配方的事件循环——module 共享
    fixture 用一次 ``asyncio.run`` 装配（#889 已验证的安全模式），装配 loop 关闭即
    server task 被取消、面板服务死亡。出图页每帧经 /api/cards/{slot}/image 拉任务
    卡贴图（raster 渲染依赖，pathtrace 程序化场景不依赖——#891 实测差异），面板死
    则 evaluate 挂起踩 10s 超时。线程版生命周期不绑任何调用方 loop：装配关闭后面板
    存活至 teardown，停止经 should_exit + join。
    """
    import asyncio
    import time

    import uvicorn

    from simulator.web.app import create_panel_app

    app = create_panel_app(world, FakeJpegRenderer(width=768, height=512))
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)

    def _serve() -> None:
        asyncio.run(server.serve())

    thread = threading.Thread(target=_serve, name="panel-test-server", daemon=True)
    thread.start()
    for _ in range(250):  # 最多等 5s 进入服务态（同 async 版预算）
        if server.started:
            break
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    return f"http://127.0.0.1:{port}", server, thread


def stop_panel_server_thread(server: object, thread: threading.Thread) -> None:
    """关面板服务线程版（对应 start_panel_server_thread 的清理）。"""
    server.should_exit = True  # type: ignore[attr-defined]
    thread.join(timeout=5)
