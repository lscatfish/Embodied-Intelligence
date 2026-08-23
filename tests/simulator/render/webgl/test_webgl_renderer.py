"""WebGLRenderer 语义测试（issue #752）：真实 headless Edge 出图。

全部标记 skipif（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）——CI 无 Edge/
GPU 时跳过，真机部署机有 Edge（Windows 标配）。断言语义化（#741 裁决，确定性
「同种子逐字节一致」已退役）：
- `render` 返回形状/dtype（3072×2048×3 uint8）；
- 渲染**不改变世界状态**（渲染前后 `world.panel_view()` 语义相等）；
- 默认场景**六色块顶面色域命中**（HSV 落在 vision DEFAULT_THRESHOLDS 各区，
  锁"好识别默认场景"）；
- 面板预览渲染器（768×512）出图尺寸正确。

测试基建与生产同构：起面板服务（render_testkit.start_panel_server，静态托管
capture.html + 任务卡 API），WebGLRenderer.page_url 指向它；headless Edge 出图页
由面板托管、同源取任务卡贴图。
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest
import pytest_asyncio
from render_testkit import start_panel_server, stop_panel_server, webgl_available

from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS
from simulator.render.camera import CAMERA_HEIGHT, CAMERA_WIDTH, VirtualCamera
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.layout import default_world

pytestmark = pytest.mark.skipif(
    not webgl_available(),
    reason="WebGL 出图需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)


def _bgr_to_hsv(bgr: tuple[int, int, int]) -> tuple[int, int, int]:
    pixel = np.array([[bgr]], dtype=np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


@pytest_asyncio.fixture
async def webgl_renderer():
    """默认布局世界 + 面板服务 + 全分辨率 WebGLRenderer（共享页面 URL）。

    浏览器预热放 asyncio.to_thread（HeadlessBrowser 首次 start 需访问面板托管的
    capture.html——若在事件循环线程同步启动，会阻塞事件循环导致 uvicorn 无法响应
    浏览器页面加载而死锁；to_thread 让事件循环保持可调度）。就绪后 capture 只走
    page.evaluate（页面已驻留浏览器进程，不再访问面板）。
    """
    import asyncio

    world = default_world(seed=42)
    panel_url, panel_task, panel_server = await start_panel_server(world)
    renderer = WebGLRenderer(camera=VirtualCamera(), page_url=lambda: panel_url + "/capture.html")
    await asyncio.to_thread(renderer.render_jpeg, world)  # 预热：浏览器启动并加载出图页
    try:
        yield world, renderer
    finally:
        renderer.close()
        await stop_panel_server(panel_task, panel_server)


@pytest.mark.asyncio
async def test_render_shape_and_dtype(webgl_renderer) -> None:
    """render 返回 3072×2048×3 uint8（全分辨率权威渲染器）。"""
    import asyncio

    world, renderer = webgl_renderer
    image = await asyncio.to_thread(renderer.render, world)  # 模拟生产 CAPTURE/frame 的 to_thread 路径
    assert image.dtype == np.uint8
    assert image.shape == (CAMERA_HEIGHT, CAMERA_WIDTH, 3)


@pytest.mark.asyncio
async def test_render_does_not_change_world_state(webgl_renderer) -> None:
    """渲染不改变世界状态：渲染前后 world.panel_view() 语义相等（渲染只读）。"""
    import asyncio

    world, renderer = webgl_renderer
    before = world.panel_view()
    await asyncio.to_thread(renderer.render, world)
    assert world.panel_view() == before


@pytest.mark.asyncio
async def test_six_block_top_colors_in_thresholds(webgl_renderer) -> None:
    """默认场景六色块顶面像素 HSV 落在检测管线对应色域（锁"好识别默认场景"）。

    方块顶面中心 = 块心 + 半边长（基系 z），经 VirtualCamera.project 取像素；
    顶面在 Lambert 光照下 ≈ 原色（方向光自上方，NdotL 截断到 1）。
    """
    import asyncio

    world, renderer = webgl_renderer
    image = await asyncio.to_thread(renderer.render, world)
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    for block in world.blocks:
        pose = world.block_pose(block)
        uv = camera.project(view, (pose.x, pose.y, pose.z + block.edge / 2.0))
        assert uv is not None, f"{block.color} 投影在近裁剪面后"
        u, v = round(uv[0]), round(uv[1])
        assert 0 <= u < CAMERA_WIDTH and 0 <= v < CAMERA_HEIGHT, f"{block.color} 投影出画面 {(u, v)}"
        h, s, val = _bgr_to_hsv(tuple(int(c) for c in image[v, u]))
        ranges = DEFAULT_THRESHOLDS[block.color.value.upper()]
        assert any(r["H"][0] <= h <= r["H"][1] for r in ranges), f"{block.color} H={h} 不在色域"
        assert s >= min(r["S"][0] for r in ranges) - 5, f"{block.color} S={s} 过低"
        assert val >= min(r["V"][0] for r in ranges) - 5, f"{block.color} V={val} 过低"


@pytest.mark.asyncio
async def test_panel_preview_render_shape() -> None:
    """面板预览渲染器（768×512，issue #642）：frame.jpeg 走低分辨率 WebGL 渲染器。"""
    import asyncio

    world = default_world(seed=42)
    panel_url, panel_task, panel_server = await start_panel_server(world)
    preview = WebGLRenderer(camera=VirtualCamera(width=768, height=512), page_url=lambda: panel_url + "/capture.html")
    try:
        await asyncio.to_thread(preview.render_jpeg, world)  # 预热浏览器（同 fixture 理由）
        image = await asyncio.to_thread(preview.render, world)
        assert image.dtype == np.uint8
        assert image.shape == (512, 768, 3)
    finally:
        preview.close()
        await stop_panel_server(panel_task, panel_server)


@pytest.mark.asyncio
async def test_lights_off_renders_significantly_darker_than_default(webgl_renderer) -> None:
    """光影模式（#752 PR-2）：lights_off 出图平均亮度显著低于 default（真实出图）。

    语义化锁定（比例断言，非绝对阈值）：default = 环境光 0.6 + 主方向光 1.0 带阴影；
    lights_off = 仅房间残余环境光 0.15、无主光、无阴影。工作台/托盘等大色块占画面
    主体，关灯档平均亮度应大幅下降（保守阈值：关灯 < 默认 × 0.5）。
    """
    import asyncio

    world, renderer = webgl_renderer
    renderer.set_lighting("default")
    bright = await asyncio.to_thread(renderer.render, world)
    renderer.set_lighting("lights_off")
    dark = await asyncio.to_thread(renderer.render, world)
    assert dark.mean() < bright.mean() * 0.5


@pytest.mark.asyncio
async def test_materials_activation_flows_into_capture(webgl_renderer) -> None:
    """表面材质（#752 PR-3）：激活材质名进入出图链路——set_materials 切换后出图成功
    （形状/dtype 不变）且世界状态不变（换材质只影响渲染，不碰世界）。

    出图页按 CapturePayload.materials 经静态路由 /materials/ fetch 档案并换
    MeshPhysicalMaterial（scene/materials.js，坏档案/未知 surface 在此抛错）——本
    测试锁链路通，**不断言观感**（材质观感由主会话人眼对照参照图把关，#743）。
    """
    import asyncio

    world, renderer = webgl_renderer
    before = world.panel_view()
    renderer.set_materials({"table": "white_paper", "tray_board": "tray_default"})
    image = await asyncio.to_thread(renderer.render, world)
    assert image.dtype == np.uint8
    assert image.shape == (CAMERA_HEIGHT, CAMERA_WIDTH, 3)
    assert world.panel_view() == before
    # 再切一档确认运行时切换可重复（第二次走档案缓存路径）
    renderer.set_materials({"table": "reflective", "tray_board": "tray_default"})
    image2 = await asyncio.to_thread(renderer.render, world)
    assert image2.dtype == np.uint8
    assert world.panel_view() == before
