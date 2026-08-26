"""simulator 渲染测试共享基建（tests/AGENTS.md「共享替身收敛 testkit」）。

- `make_capture_service()`：CAPTURE 出图服务工厂——复用生产 `CaptureService` 与
  快照数学（RenderState.snapshot 原子组装），renderer 缺省 FakeJpegRenderer。
  面板/视觉 TCP/runner 等协议与状态链路测试经它注入完整出图链（快照组装是生产
  代码，不再需要替身复刻；#923）。
- `make_render_state()`：默认渲染状态工厂（内置默认光照定义 + 生产材质目录 +
  默认激活档/零畸变）——面板渲染路由与 RenderState 行为测试的共享起点。
- `FakeJpegRenderer`：只伪造浏览器 I/O 的假渲染器——固定返回指定分辨率 JPEG
  字节，记录公开调用（prepare/render 收到的 RenderSnapshot）供接线断言。渲染器
  是服务对象（I/O 编排层），测试替身伪造其 I/O 边界即可，不涉及生产数学（不违反
  「fake 不得复刻生产公式」）。#923 后 renderer 零渲染参数状态——光照/材质/畸变
  断言一律走 RenderState（替身不再记录状态，Recording 系列已删）。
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

from simulator.config.mount import DEFAULT_LIGHTING, DEFAULT_LIGHTING_ACTIVE, DEFAULT_MATERIALS
from simulator.render.camera import VirtualCamera, validate_distortion
from simulator.render.capture import CaptureService
from simulator.render.materials import load_material_catalog
from simulator.render.renderer import SceneRenderer
from simulator.render.snapshot import RenderSnapshot
from simulator.render.state import RenderState
from simulator.world.world import SimWorld

# 默认相机畸变（无畸变，对齐 simulator.yaml 缺省）
NO_DISTORTION = validate_distortion((0.0, 0.0, 0.0, 0.0, 0.0))


def make_render_state(**overrides) -> RenderState:
    """默认渲染状态（内置默认光照 + 生产材质目录 + 默认激活档/零畸变）。

    overrides 透传 RenderState 构造参数（lighting/active_lighting/active_materials/
    distortion），供测试定制激活档或畸变初值。
    """
    params: dict = {
        "lighting": DEFAULT_LIGHTING,
        "materials": load_material_catalog(),
        "active_lighting": DEFAULT_LIGHTING_ACTIVE,
        "active_materials": dict(DEFAULT_MATERIALS),
        "distortion": NO_DISTORTION,
    }
    params.update(overrides)
    return RenderState(**params)


def make_capture_service(
    world: SimWorld,
    *,
    renderer: SceneRenderer | None = None,
    state: RenderState | None = None,
    camera: VirtualCamera | None = None,
    width: int = 3072,
    height: int = 2048,
) -> CaptureService:
    """CAPTURE 出图服务工厂：生产 CaptureService + 快照数学 + 缺省 FakeJpegRenderer。

    协议/状态链路测试（面板 REST、视觉 TCP、runner 起停）注入它——快照组装走生产
    代码（RenderState.snapshot），renderer 边界伪造（不渲染）。width/height 在未
    显式传 camera 时构造 VirtualCamera 用（预览低分辨率传 width=768/height=512）。
    """
    return CaptureService(
        world,
        state if state is not None else make_render_state(),
        camera if camera is not None else VirtualCamera(width=width, height=height),
        renderer if renderer is not None else FakeJpegRenderer(width=width, height=height),
    )


class FakeJpegRenderer(SceneRenderer):
    """固定返回指定分辨率 JPEG 的假渲染器（只伪造 I/O，不渲染）。

    记录公开调用（snapshots 按序追加 prepare/render 收到的 RenderSnapshot、
    prepare_calls/close_calls 计数）供接线断言（如 runner「prepare 先于 TCP 启动」）。
    render 返回一张纯灰 BGR 图，render_jpeg 由基类 render → cv2 编码。渲染内容/
    颜色语义断言走真实 WebGLRenderer（render/webgl/）。
    """

    def __init__(self, width: int = 3072, height: int = 2048) -> None:
        self.width = width
        self.height = height
        self.snapshots: list[RenderSnapshot] = []
        self.prepare_calls = 0
        self.close_calls = 0

    def prepare(self, snapshot: RenderSnapshot) -> None:
        self.prepare_calls += 1
        self.snapshots.append(snapshot)

    def render(self, snapshot: RenderSnapshot) -> np.ndarray:
        self.snapshots.append(snapshot)
        return np.full((self.height, self.width, 3), 100, dtype=np.uint8)

    def close(self) -> None:
        self.close_calls += 1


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
    page_url。内部预览出图服务用 FakeJpegRenderer（出图页不调 /api/frame.jpeg）。
    """
    import uvicorn

    from simulator.web.app import create_panel_app

    app = create_panel_app(world, make_capture_service(world, width=768, height=512))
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

    app = create_panel_app(world, make_capture_service(world, width=768, height=512))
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
