# SPDX-License-Identifier: Apache-2.0
"""simulator 渲染测试共享基建（tests/AGENTS.md「共享替身收敛 testkit」）。

- `make_capture_service()`：CAPTURE 出图服务工厂——复用生产 `CaptureService` 与
  快照数学（RenderState.snapshot 原子组装），renderer 缺省 FakeJpegRenderer。
  面板/视觉 TCP/runner 等协议与状态链路测试经它注入完整出图链（快照组装是生产
  代码，不再需要替身复刻；#923）。构造时经公开 API 预热激活材质的程序纹理
  （进程级缓存首算 ~2.9s，移出首个 CAPTURE 的客户端超时窗口；#1177）。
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
  事件循环（#960 后任务卡内容随快照下发，出图页对面板的运行时依赖已删除；线程版
  保留供出图页加载/静态资源阶段使用）。
- 任务卡纹理方向 fixture（#960，GPU 语义）：`asymmetric_card_png()` 四象限不对称
  卡 + `card_quadrant_pixels()` 投影 oracle 定位 + `assert_card_quadrant_orientation()`
  通道优势断言——WebGL raster/pathtrace 共用，锁 UV 不镜像不倒置。
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import cv2
import numpy as np

from simulator.config.mount import (
    DEFAULT_CAMERA_FOV_DEG,
    DEFAULT_LIGHTING,
    DEFAULT_LIGHTING_ACTIVE,
    DEFAULT_MATERIALS,
    DEFAULT_TRAY_LINE_WIDTH_M,
)
from simulator.render.camera import VirtualCamera, validate_distortion
from simulator.render.capture import CaptureService
from simulator.render.materials import load_material_catalog
from simulator.render.renderer import SceneRenderer
from simulator.render.snapshot import RenderSnapshot
from simulator.render.state import RenderState
from simulator.render.textures import generate_surface_texture
from simulator.world.entities import CARD_HALF_X, CARD_HALF_Y
from simulator.world.world import SimWorld

# 默认相机畸变（无畸变，对齐 simulator.yaml 缺省）
NO_DISTORTION = validate_distortion((0.0, 0.0, 0.0, 0.0, 0.0))


def make_render_state(**overrides) -> RenderState:
    """默认渲染状态（内置默认光照 + 生产材质目录 + 默认激活档/零畸变）。

    overrides 透传 RenderState 构造参数（lighting/active_lighting/active_materials/
    distortion/tray_line_width/camera_fov_deg），供测试定制激活档、畸变初值、
    框线线宽或相机视场角。
    """
    params: dict = {
        "lighting": DEFAULT_LIGHTING,
        "materials": load_material_catalog(),
        "active_lighting": DEFAULT_LIGHTING_ACTIVE,
        "active_materials": dict(DEFAULT_MATERIALS),
        "distortion": NO_DISTORTION,
        "tray_line_width": DEFAULT_TRAY_LINE_WIDTH_M,
        "camera_fov_deg": DEFAULT_CAMERA_FOV_DEG,
    }
    params.update(overrides)
    return RenderState(**params)


def _prewarm_surface_textures(state: RenderState) -> None:
    """构造期预热激活材质的程序纹理（进程级缓存；#1177）。

    默认激活材质 paper/steel 首次 snapshot 现算程序纹理 ~2.9s，若落在首个
    CAPTURE 的客户端超时窗口内，xdist 并发下会击穿 VmClient deadline（#1177）。
    纹理注册表 DEFAULT_TEXTURE_REGISTRY 是进程级缓存，这里在服务构造时（任何
    server/客户端就绪前）经公开 API 预热一次，后续 snapshot 全部命中缓存——把
    一次性冷成本移出超时窗口（与 #991 同源，收敛到共享 testkit 一处）。只走公开
    接口：激活材质经 RenderState.view().materials_payload()，纹理族/版本来自档案
    载荷的 texture 声明；未声明纹理的表面跳过，不产生任何额外生成。
    """
    for surface, profile in state.view().materials_payload().items():
        family = profile.get("texture")
        version = profile.get("texture_spec_version")
        if family:
            generate_surface_texture(family, version)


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
    构造即预热激活材质程序纹理（_prewarm_surface_textures，#1177）。
    """
    effective_state = state if state is not None else make_render_state()
    _prewarm_surface_textures(effective_state)
    return CaptureService(
        world,
        effective_state,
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
    """  # noqa: D401 - 既有 docstring 历史口径保留（#891 实测记录）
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


# ---------- 任务卡纹理方向锁定 fixture（#960 GPU 语义；WebGL raster/pathtrace 共用） ----------

# 四象限不对称卡（RGB，#955 起与 spec 字面排布统一）：图像上半 = 卡局部 +Y、
# 图像右 = 卡局部 +X——上下与左右双轴不对称，UV 镜像/倒置任一都会使采样错象限
CARD_QUADRANT_RGB = {
    "red": (255, 0, 0),  # 局部 (-X, +Y)
    "green": (0, 255, 0),  # 局部 (+X, +Y)
    "blue": (0, 0, 255),  # 局部 (-X, -Y)
    "yellow": (255, 255, 0),  # 局部 (+X, -Y)
}

# 四象限中心偏移（卡局部系，#1141 起唯一数据源）：投影定位与失败消息的象限符号
# 均由此派生——此前消息文案与 offsets 是两份独立字面量，前者 X 符号整体抄反
CARD_QUADRANT_OFFSETS = {
    "red": (-CARD_HALF_X / 2, CARD_HALF_Y / 2),  # 局部 (-X, +Y)
    "green": (CARD_HALF_X / 2, CARD_HALF_Y / 2),  # 局部 (+X, +Y)
    "blue": (-CARD_HALF_X / 2, -CARD_HALF_Y / 2),  # 局部 (-X, -Y)
    "yellow": (CARD_HALF_X / 2, -CARD_HALF_Y / 2),  # 局部 (+X, -Y)
}


def asymmetric_card_png(size: int = 64) -> bytes:
    """四象限不对称任务卡 PNG（#960 方向锁定 fixture，手写纯色象限 + 中心黑白条）。

    图像行 0 = 数据首行 = 卡局部 +Y 侧（Python 规范化像素与 JS 行序预翻转的
    上下游约定由 GPU 测试锁死，勿在此复刻解码数学）。排布 = spec 字面角色
    （#955：左上红、右上绿、左下蓝、右下黄——与 native 闸 fixture 同构）；
    #955 起中心加水平黑带 + 上缘白线（四象限采样点距象限边界 ~半宽/4，不被
    条带触碰，既有 #960 断言不受影响）。
    """
    half = size // 2
    bgr_quadrants = {  # np 数组按 BGR 填充（cv2.imencode 输入）
        "red": (0, 0, 255),
        "green": (0, 255, 0),
        "blue": (255, 0, 0),
        "yellow": (0, 255, 255),
    }
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:half, :half] = bgr_quadrants["red"]  # 上左 = (-X, +Y)
    image[:half, half:] = bgr_quadrants["green"]  # 上右 = (+X, +Y)
    image[half:, :half] = bgr_quadrants["blue"]  # 下左 = (-X, -Y)
    image[half:, half:] = bgr_quadrants["yellow"]  # 下右 = (+X, -Y)
    # 中心水平条：黑带（全宽中段）+ 上缘白线（偏 +Y 侧——上下翻转后白线偏移，
    # 四色象限之外的额外倒置标记，人眼并排检查辅助）
    band = max(2, size // 16)
    image[half - band : half + band, size // 4 : 3 * size // 4] = (0, 0, 0)
    image[half - band : half - band + 2, size // 4 : 3 * size // 4] = (255, 255, 255)
    ok, buffer = cv2.imencode(".png", image)
    assert ok
    return buffer.tobytes()


def uniform_card_png(rgb: tuple[int, int, int], size: int = 64) -> bytes:
    """整图单色任务卡 PNG（换图命中断言用）。"""
    image = np.full((size, size, 3), (rgb[2], rgb[1], rgb[0]), dtype=np.uint8)  # RGB → BGR
    ok, buffer = cv2.imencode(".png", image)
    assert ok
    return buffer.tobytes()


def hover_over_card(world: SimWorld, slot_index: int, z: float = 0.40) -> None:
    """把法兰悬停到任务卡正上方（x 预偏 −CAMERA_DX_DEFAULT，光心对准卡心）。

    方向/换图 GPU 测试的共享摆位（raster 与 pathtrace 同一装配，评审 M6 收敛）：
    契约 fixture 的相机在六方块条带上方，任务卡（默认 ±0.22 y，#1424）不在其
    视野内——先把工具头挪过去（move_flange 同步沉降，卡为非物理实体不受影响）。
    """
    from robot_protocol.pose import RobotPose
    from simulator.world.entities import CAMERA_DX_DEFAULT
    from simulator.world.spring import FLANGE_DOWN_QUATERNION

    card = next(c for c in world.task_cards if c.slot_index == slot_index)
    base_x, base_y = world.table_to_base(card.x, card.y)
    world.move_flange(
        RobotPose(
            x=base_x - CAMERA_DX_DEFAULT,
            y=base_y,
            z=z,
            qw=FLANGE_DOWN_QUATERNION[0],
            qx=FLANGE_DOWN_QUATERNION[1],
            qy=FLANGE_DOWN_QUATERNION[2],
            qz=FLANGE_DOWN_QUATERNION[3],
        )
    )


def card_quadrant_pixels(world: SimWorld, slot_index: int) -> dict[str, tuple[float, float]]:
    """卡四象限中心的投影像素（公开 oracle：VirtualCamera.project；含卡 yaw）。

    象限中心 = 卡心 ± (半宽/2, 半高/2)（卡局部系，偏移唯一来源
    CARD_QUADRANT_OFFSETS），经卡 yaw → 工作台局部 → 基系 → project；
    采样点距象限边界 ~半宽/4（远离插值边缘）。
    """
    import math

    from simulator.render.camera import VirtualCamera
    from simulator.world.entities import CARD_Z

    card = next(c for c in world.task_cards if c.slot_index == slot_index)
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    pixels: dict[str, tuple[float, float]] = {}
    cos_y, sin_y = math.cos(card.yaw), math.sin(card.yaw)
    for name, (dx, dy) in CARD_QUADRANT_OFFSETS.items():
        local_x = card.x + dx * cos_y - dy * sin_y
        local_y = card.y + dx * sin_y + dy * cos_y
        base_x, base_y = world.table_to_base(local_x, local_y)
        uv = camera.project(view, (base_x, base_y, CARD_Z))
        assert uv is not None, f"任务卡 {slot_index} 象限 {name} 投影在近裁剪面后（摆位失效）"
        u, v = uv
        assert 4 < u < camera.width - 4 and 4 < v < camera.height - 4, (
            f"任务卡 {slot_index} 象限 {name} 投影 {(u, v)} 贴画面边缘（摆位失效，采样无余量）"
        )
        pixels[name] = (u, v)
    return pixels


def assert_card_quadrant_orientation(image: np.ndarray, world: SimWorld, slot_index: int, label: str) -> None:
    """GPU 出图四象限方向断言（#960：UV 不镜像、不倒置）。

    以 `VirtualCamera.project` 为公开几何 oracle 定位卡四象限中心，采样出图像素
    （3×3 中位）按通道优势匹配 fixture 象限色——行序翻转/UV 镜像任一实现错误都
    会使采样落到错误象限而红。失败消息的象限符号由 CARD_QUADRANT_OFFSETS 派生、
    采样像素坐标随消息给出（对齐 native 闸形态），与采样点单一数据源（#1141）。
    """
    for name, (u, v) in card_quadrant_pixels(world, slot_index).items():
        ui, vi = round(u), round(v)
        dx, dy = CARD_QUADRANT_OFFSETS[name]
        spot = f"局部 ({'+' if dx > 0 else '-'}X,{'+' if dy > 0 else '-'}Y) 象限像素 ({ui},{vi})"
        patch = image[vi - 1 : vi + 2, ui - 1 : ui + 2].reshape(-1, 3)
        blue, green, red = (float(c) for c in np.median(patch, axis=0))
        margin = 40.0
        if name == "red":
            assert red > green + margin and red > blue + margin, (
                f"[{label}] {spot} 采样 RGB=({red:.0f},{green:.0f},{blue:.0f}) 非红（任务卡纹理上下倒置或左右镜像）"
            )
        elif name == "green":
            assert green > red + margin and green > blue + margin, (
                f"[{label}] {spot} 采样 RGB=({red:.0f},{green:.0f},{blue:.0f}) 非绿（任务卡纹理上下倒置或左右镜像）"
            )
        elif name == "blue":
            assert blue > red + margin and blue > green + margin, (
                f"[{label}] {spot} 采样 RGB=({red:.0f},{green:.0f},{blue:.0f}) 非蓝（任务卡纹理上下倒置或左右镜像）"
            )
        else:
            assert red > blue + margin and green > blue + margin, (
                f"[{label}] {spot} 采样 RGB=({red:.0f},{green:.0f},{blue:.0f}) 非黄（任务卡纹理上下倒置或左右镜像）"
            )
