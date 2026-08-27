# SPDX-License-Identifier: Apache-2.0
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

import math

import cv2
import numpy as np
import pytest
from render_testkit import (
    start_panel_server,
    start_panel_server_thread,
    stop_panel_server,
    stop_panel_server_thread,
    webgl_available,
)

from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS
from simulator.render.camera import CAMERA_HEIGHT, CAMERA_WIDTH, VirtualCamera
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.layout import default_world

pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="WebGL 出图需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "webgl_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器并发抢独显会互相拖超时（路径追踪着色器编译尤甚）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]


def _bgr_to_hsv(bgr: tuple[int, int, int]) -> tuple[int, int, int]:
    pixel = np.array([[bgr]], dtype=np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


def _reset_baseline(renderer) -> None:
    """共享渲染器复位基态（#891）：lighting=default、腕部光开、零畸变、无材质。

    用例渲染前先自复位、再设置自己要测的状态——顺序无关、自描述（同 #889
    先例：共享渲染器有状态，用例不得依赖新实例默认值。materials 用例后必须复位
    材质、distortion 用例后必须复位畸变，否则污染后续用例的出图）。
    """
    renderer.set_lighting("default")
    renderer.set_wrist_light(True)
    renderer.set_distortion((0.0, 0.0, 0.0, 0.0, 0.0))
    renderer.set_materials(None)


@pytest.fixture(scope="module")
def webgl_renderer():
    """默认布局世界 + 面板服务 + 全分辨率 WebGLRenderer，module 级共享（issue #891）。

    原为函数级 async fixture：每用例各自 launch 全新 headless Edge（预热渲染 +
    关闭各一次），webgl_gpu 组串行下 teardown 实测卡满 HeadlessBrowser.close 的
    join(10s) 预算（2×10.1s，占该文件 24.5s 的 ~20s）——同 #889 pathtrace 先例提
    module 级共享：浏览器启动只付一次。用同步 fixture 内一次 ``asyncio.run`` 装配，
    不经过 pytest-asyncio 的 loop 机制（其 1.4 的 function 级测试 loop 无法承载
    async module fixture，实测 worker 崩死，[gw0] node down——#889 已踩）。

    **面板必须线程版保活（#891 根因）**：raster 出图页每帧经 /api/cards/{slot}/image
    拉任务卡贴图——面板服务死则 evaluate 挂起踩 10s 超时。若面板随装配 asyncio.run
    关闭（async 版 serve_task 绑装配 loop），共享 fixture 的用例渲染必然超时（实测
    4/9 失败）；pathtrace 程序化场景不拉贴图故 #889 同模式可过。故用
    start_panel_server_thread：面板跑独立线程，装配关闭后存活至 teardown，出图页
    同源 URL 全程有效。预热（浏览器启动 + 出图页加载）在装配内完成。世界共享
    （渲染只读，test_render_does_not_change_world_state 锁定该契约），wrist_light=True
    对齐生产（runner 以 world.toolhead.light_on 为腕部光初值，light_on 默认 True——
    「顶灯 + 腕部灯开」是现场常态，#795 双光源模型）。共享渲染器有状态，用例不得
    依赖新实例默认值：每个用例渲染前自行复位基态（set_lighting("default") +
    set_wrist_light(True) + 零畸变 + 无材质），自描述且顺序无关。依赖构造缺省光态
    语义与不同分辨率的用例（capture_page / panel_preview）保留独立实例（async 版
    面板，各自 loop 内配对）。
    """
    import asyncio

    world = default_world(seed=42)
    panel_url, panel_server, panel_thread = start_panel_server_thread(world)

    async def _warm() -> None:
        await asyncio.to_thread(renderer.render_jpeg, world)  # 预热：浏览器启动并加载出图页

    renderer = WebGLRenderer(camera=VirtualCamera(), page_url=lambda: panel_url + "/capture.html", wrist_light=True)
    asyncio.run(_warm())
    yield world, renderer
    renderer.close()
    stop_panel_server_thread(panel_server, panel_thread)


@pytest.mark.asyncio
async def test_render_shape_and_dtype(webgl_renderer) -> None:
    """render 返回 3072×2048×3 uint8（全分辨率权威渲染器）。"""
    import asyncio

    world, renderer = webgl_renderer
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
    image = await asyncio.to_thread(renderer.render, world)  # 模拟生产 CAPTURE/frame 的 to_thread 路径
    assert image.dtype == np.uint8
    assert image.shape == (CAMERA_HEIGHT, CAMERA_WIDTH, 3)


@pytest.mark.asyncio
async def test_render_does_not_change_world_state(webgl_renderer) -> None:
    """渲染不改变世界状态：渲染前后 world.panel_view() 语义相等（渲染只读）。"""
    import asyncio

    world, renderer = webgl_renderer
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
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
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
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
async def test_ambient_only_renders_significantly_darker_than_default(webgl_renderer) -> None:
    """环境光档（#795 双光源模型）：ambient_only 出图平均亮度显著低于 default（真实出图）。

    语义化锁定（比例断言，非绝对阈值）：default = 环境光 0.6 + 主方向光 1.0 带阴影；
    ambient_only = 仅房间残余环境光 0.15、无主光、无阴影。腕部光两层都固定关
    （隔离环境光层变量——正交两层各自独立生效，腕部光语义由腕部光测试锁定）。
    工作台/托盘等大色块占画面主体，残余环境光档平均亮度应大幅下降（保守阈值：
    < 默认 × 0.5）。
    """
    import asyncio

    world, renderer = webgl_renderer
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
    renderer.set_wrist_light(False)
    renderer.set_lighting("default")
    bright = await asyncio.to_thread(renderer.render, world)
    renderer.set_lighting("ambient_only")
    dark = await asyncio.to_thread(renderer.render, world)
    assert dark.mean() < bright.mean() * 0.5


@pytest.mark.asyncio
async def test_capture_page_wrist_light_defaults_off_without_payload(webgl_renderer) -> None:
    """出图页腕部光初始默认关（#795 §3.3）：不携 wrist_light 光态的出图请求
    （构造缺省 None）保持关闭——同一出图页上，未携带光态的出图与显式腕部关
    出图亮度一致（不静默开灯）。生产 runner 恒显式下发光态；本测试锁「未携带
    = 关」的确定性默认值（不携光态的调用方得到「无腕部光」旧观感基线）。

    实现：构造缺省 wrist_light=None 的独立渲染器（自带出图页），先未携带光态
    出图（页面初始默认应生效），再显式 set_wrist_light(False) 出图对拍——若
    初始默认被误改为开，第一帧会显著更亮、两帧均值拉开。
    """
    import asyncio

    world = default_world(seed=42)
    panel_url, panel_task, panel_server = await start_panel_server(world)
    renderer = WebGLRenderer(
        camera=VirtualCamera(), page_url=lambda: panel_url + "/capture.html", lighting="ambient_only"
    )
    try:
        await asyncio.to_thread(renderer.render_jpeg, world)  # 预热浏览器（同 fixture 理由）
        unset = await asyncio.to_thread(renderer.render, world)  # 未携带光态 → 页面初始默认（应 = 关）
        renderer.set_wrist_light(False)
        explicit_off = await asyncio.to_thread(renderer.render, world)
        assert unset.mean() == pytest.approx(explicit_off.mean(), rel=0.05)
    finally:
        renderer.close()
        await stop_panel_server(panel_task, panel_server)


@pytest.mark.asyncio
async def test_wrist_light_toggle_changes_brightness_in_ambient_only(webgl_renderer) -> None:
    """腕部光层（#795：DO_00 协议为源）：残余环境光环境下腕部光开/关出图亮度显著
    不同（真实出图）——环境光压到只剩残余量时腕部光是唯一主光源，开关差异最大。

    同时锁正交性：腕部光开关不动环境光层（环境档全程 ambient_only 不变，亮度差
    只能来自腕部光）。保守阈值：腕部开 > 腕部关 × 1.5。
    """
    import asyncio

    world, renderer = webgl_renderer
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
    renderer.set_lighting("ambient_only")
    renderer.set_wrist_light(True)
    lit = await asyncio.to_thread(renderer.render, world)
    renderer.set_wrist_light(False)
    unlit = await asyncio.to_thread(renderer.render, world)
    assert renderer.lighting == "ambient_only"  # 环境档未被腕部光切换影响
    assert lit.mean() > unlit.mean() * 1.5


@pytest.mark.asyncio
async def test_distortion_warp_matches_project_camera(webgl_renderer) -> None:
    """镜头畸变（#795 GLSL 后处理）与 project_camera 同一数学模型对拍（真实出图）。

    非零畸变（k1 桶形主项）出图后逐方块像素采样：project_camera（带同系数）预测的
    畸变像素处须命中该块色域（内容确实被 warp 到预测位置——GLSL 反向迭代 =
    Python 正向模型的逆）；位移最大方块的针孔（无畸变）预测像素处须**不**命中
    同色（内容已挪走，排除直通路径）。不用 DetectionService 质心：托盘槽色块与
    方块同六色，warp 后按色检测有歧义；像素采样无歧义。另锁形状/dtype 不变、
    世界状态不变。
    """
    import asyncio

    world, renderer = webgl_renderer
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
    coeffs = (-0.5, 0.0, 0.0, 0.0, 0.0)  # 桶形主项：边缘位移逾 200px，远超采样容差
    before = world.panel_view()
    renderer.set_distortion(coeffs)
    image = await asyncio.to_thread(renderer.render, world)
    assert image.dtype == np.uint8
    assert image.shape == (CAMERA_HEIGHT, CAMERA_WIDTH, 3)
    assert world.panel_view() == before

    pinhole = VirtualCamera()
    distorted = VirtualCamera(distortion=coeffs)
    view = pinhole.view_from_toolhead(world.toolhead)
    max_shift = 0.0
    max_shift_pin = None
    max_shift_ranges = None
    for block in world.blocks:
        pose = world.block_pose(block)
        point = (pose.x, pose.y, pose.z + block.edge / 2.0)
        uv_pin = pinhole.project(view, point)
        uv_dis = distorted.project(view, point)
        assert uv_pin is not None and uv_dis is not None, f"{block.color} 投影在近裁剪面后"
        ranges = DEFAULT_THRESHOLDS[block.color.value.upper()]
        # 畸变预测像素：命中该块色域（GLSL 与 project_camera 同一模型）
        h, s, val = _bgr_to_hsv(tuple(int(c) for c in image[round(uv_dis[1]), round(uv_dis[0])]))
        assert any(r["H"][0] <= h <= r["H"][1] for r in ranges), (
            f"{block.color} 畸变预测像素 {uv_dis} H={h} 不在色域（warp 与 project_camera 不一致）"
        )
        assert s >= min(r["S"][0] for r in ranges) - 5, f"{block.color} 畸变预测像素 S={s} 过低"
        shift = math.hypot(uv_dis[0] - uv_pin[0], uv_dis[1] - uv_pin[1])
        if shift > max_shift:
            max_shift, max_shift_pin, max_shift_ranges = shift, uv_pin, ranges
    # 位移最大方块的针孔预测像素：内容已挪走，不再命中同色（排除直通路径）
    assert max_shift > 50.0, f"warp 最大位移 {max_shift:.1f}px 不足，无法区分畸变/直通路径"
    h, s, val = _bgr_to_hsv(tuple(int(c) for c in image[round(max_shift_pin[1]), round(max_shift_pin[0])]))
    assert not any(r["H"][0] <= h <= r["H"][1] and s >= r["S"][0] - 5 for r in max_shift_ranges), (
        f"针孔预测像素 {max_shift_pin} 仍命中同色（H={h} S={s}）——内容未被 warp，疑为直通路径"
    )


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
    _reset_baseline(renderer)  # 共享渲染器自复位基态（#891）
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
