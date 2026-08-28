"""WebGL 光栅出图语义测试（issue #752；#923 快照架构；#926 收敛共享契约）。

业务断言（形状/无副作用/六色检测/双光源/材质/畸变）已收敛到共享契约
`tests/simulator/render/contract.py`（WebGL/OptiX 单一实现，#926）；本文件在
真实 headless Edge（raster 引擎）上执行共享契约，并保留 WebGL 专属的面板预览
低分辨率出图测试。skipif（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）。

测试基建与生产同构（#923）：面板服务线程版保活（#891：raster 出图页每帧经
/api/cards 拉任务卡贴图，面板死则 evaluate 挂起），出图走生产 `CaptureService`
（快照原子组装 + 真 WebGLRenderer），契约摆位由 `make_contract_rig` 提供
（六方块条带正上方悬停，托盘槽不在画面 → 每色恰 1 检出可判串色）。
"""

from __future__ import annotations

import numpy as np
import pytest
from render.contract import RendererContract, assert_renderer_contract, make_contract_rig
from render_testkit import (
    assert_card_quadrant_orientation,
    asymmetric_card_png,
    make_render_state,
    start_panel_server,
    start_panel_server_thread,
    stop_panel_server,
    stop_panel_server_thread,
    uniform_card_png,
    webgl_available,
)

from simulator.render.camera import VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.entities import CAMERA_DX_DEFAULT
from simulator.world.layout import default_world
from simulator.world.spring import FLANGE_DOWN_QUATERNION

pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="WebGL 出图需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试（WebGL/OptiX）同组串行：并发抢独显互相拖超时（#926 统一 render_gpu 组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]


@pytest.fixture(scope="module")
def webgl_renderer():
    """契约摆位世界 + 面板服务（线程版保活）+ 共享 RenderState + 全分辨率 raster
    出图服务，module 级共享（issue #891：浏览器启动只付一次）。

    用同步 fixture 内一次 ``asyncio.run`` 装配，不经过 pytest-asyncio 的 loop
    机制（其 1.4 的 function 级测试 loop 无法承载 async module fixture，实测
    worker 崩死——#889 已踩）。世界共享（渲染只读，契约「无副作用」节锁定该
    契约），契约每节自复位基态、顺序无关。
    """
    import asyncio

    world, state = make_contract_rig()
    panel_url, panel_server, panel_thread = start_panel_server_thread(world)
    capture = CaptureService(world, state, VirtualCamera(), WebGLRenderer(page_url=lambda: panel_url + "/capture.html"))

    async def _warm() -> None:
        await asyncio.to_thread(capture.render_jpeg)  # 预热：浏览器启动并加载出图页（prepare 同语义）

    try:
        asyncio.run(_warm())
    except BaseException:
        # 装配预热失败：先回收渲染器、保证停面板线程再原样抛出（teardown 不执行，自清理）
        try:
            capture.close()
        finally:
            stop_panel_server_thread(panel_server, panel_thread)
        raise
    yield world, state, capture
    try:
        capture.close()
    finally:
        stop_panel_server_thread(panel_server, panel_thread)


@pytest.mark.asyncio
async def test_webgl_raster_renderer_contract(webgl_renderer) -> None:
    """共享渲染契约（raster 引擎）：形状/无副作用/六色/双光源/材质/畸变六节
    （断言单一实现在 contract.py，WebGL 与 OptiX 同一合同）。"""
    import asyncio

    world, state, capture = webgl_renderer
    await asyncio.to_thread(
        assert_renderer_contract, capture, RendererContract(world=world, state=state, label="webgl/raster")
    )


@pytest.mark.asyncio
async def test_panel_preview_render_shape() -> None:
    """面板预览渲染器（768×512，issue #642）：frame.jpeg 走低分辨率出图服务。"""
    import asyncio

    world = default_world(seed=42)
    panel_url, panel_task, panel_server = await start_panel_server(world)
    state = make_render_state()
    preview = CaptureService(
        world,
        state,
        VirtualCamera(width=768, height=512),
        WebGLRenderer(page_url=lambda: panel_url + "/capture.html", engine="raster"),
    )
    try:
        await asyncio.to_thread(preview.render_jpeg)  # 预热浏览器（同 fixture 理由）
        image = await asyncio.to_thread(preview.render)
        assert image.dtype == np.uint8
        assert image.shape == (512, 768, 3)
    finally:
        preview.close()
        await stop_panel_server(panel_task, panel_server)


def hover_over_card(world, slot_index: int, z: float = 0.40) -> None:
    """把法兰悬停到任务卡正上方（x 预偏 −CAMERA_DX_DEFAULT，光心对准卡心）。

    契约 fixture 的相机在六方块条带上方，任务卡（局部 ±0.16 y）不在其视野内——
    方向/换图测试先把工具头挪过去（move_flange 同步沉降，卡为非物理实体不受影响）。
    """
    from robot_protocol.pose import RobotPose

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


@pytest.mark.asyncio
async def test_card_texture_orientation_and_update_hits(webgl_renderer) -> None:
    """任务卡纹理方向 + 换图命中（#960 GPU 语义，raster）：四象限不对称卡经
    VirtualCamera.project() oracle 采样四个象限，锁 UV 不镜像、不倒置；整图换色后
    下一帧命中新内容。

    本测试把法兰挪到卡上方（共享 fixture 相机原在六方块条带上方、任务卡不在其
    视野），结束前恢复原位姿——契约测试的标志点摆位不被污染（顺序无关）。
    """
    import asyncio

    world, state, capture = webgl_renderer
    original_pose = world.toolhead.flange
    try:
        hover_over_card(world, slot_index=1)
        world.set_card_image(1, asymmetric_card_png())
        image = await asyncio.to_thread(capture.render)
        assert_card_quadrant_orientation(image, world, slot_index=1, label="webgl/raster/card")

        # 换图（整图纯紫 RGB (128,0,255)）：下一帧卡中心采样命中新内容
        world.set_card_image(1, uniform_card_png((128, 0, 255)))
        swapped = await asyncio.to_thread(capture.render)
        u, v = card_center_pixel(world, 1)
        patch = swapped[round(v) - 1 : round(v) + 2, round(u) - 1 : round(u) + 2].reshape(-1, 3)
        blue, green, red = (float(c) for c in np.median(patch, axis=0))
        assert blue > red + 40.0 and green < min(red, blue), (
            f"换图后卡中心采样 RGB=({red:.0f},{green:.0f},{blue:.0f}) 非紫色（增量纹理未命中新内容）"
        )
        # 换图后继续出图（后续帧零更新传输仍正常）
        again = await asyncio.to_thread(capture.render)
        assert again.shape == (2048, 3072, 3)
    finally:
        world.move_flange(original_pose)


def card_center_pixel(world, slot_index: int) -> tuple[float, float]:
    """卡中心投影像素（象限 oracle 四点均值 = 卡心；同一投影数学源）。"""
    from render_testkit import card_quadrant_pixels

    quadrants = card_quadrant_pixels(world, slot_index)
    us = [u for u, _ in quadrants.values()]
    vs = [v for _, v in quadrants.values()]
    return (sum(us) / len(us), sum(vs) / len(vs))


@pytest.mark.asyncio
async def test_renderer_survives_panel_shutdown() -> None:
    """面板服务停掉后已启动的 WebGL renderer 仍能用快照出图（#960：/api/cards
    旁路已删除——任务卡内容随 texture_updates 增量下发，出图页零网络依赖）。"""
    import asyncio

    world = default_world(seed=42)
    panel_url, panel_server, panel_thread = start_panel_server_thread(world)
    state = make_render_state()
    hover_over_card(world, slot_index=2)
    world.set_card_image(2, asymmetric_card_png())
    capture = CaptureService(world, state, VirtualCamera(), WebGLRenderer(page_url=lambda: panel_url + "/capture.html"))
    try:
        await asyncio.to_thread(capture.render_jpeg)  # 预热：浏览器加载出图页 + 首帧全量纹理
        stop_panel_server_thread(panel_server, panel_thread)  # 面板停服
        image = await asyncio.to_thread(capture.render)  # 停服后仍出图（卡内容来自快照）
        assert image.shape == (2048, 3072, 3)
        assert_card_quadrant_orientation(image, world, slot_index=2, label="webgl/raster/panel-down")
    finally:
        capture.close()
        if panel_thread.is_alive():  # 预热失败路径：面板可能未停，补清理
            stop_panel_server_thread(panel_server, panel_thread)
