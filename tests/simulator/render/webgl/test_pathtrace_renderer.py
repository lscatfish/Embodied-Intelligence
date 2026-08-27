# SPDX-License-Identifier: Apache-2.0
"""路径追踪出图引擎语义测试（拟真渲染 2026-08-24，scene/pathtrace/）。

真实 headless Edge 出图，全部标记 skipif（无浏览器/GPU 环境跳过，同
test_webgl_renderer.py 口径，登记见 tests/AGENTS.md）。断言语义化：
- `render` 返回形状/dtype（3072×2048×3 uint8）；
- 渲染**不改变世界状态**（渲染前后 `world.panel_view()` 语义相等）；
- 默认场景**六色块顶面色域命中**（PT 照明下 HSV 仍落 vision DEFAULT_THRESHOLDS，
  锁"拟真不破坏好识别默认场景"红线）；
- **双光源两层亮度语义在 PT 下成立**（环境档对比 + 腕部光开关对比，#795 语义
  在路径追踪引擎的镜像锁定）。

测试一律低采样（pt_samples=4~8）——语义断言不吃采样数（噪点由生产默认 16 采样
+ 降噪承担，观感由主会话人眼把关）。`pt_renderer` 为 module 级共享渲染器（#889）：
浏览器启动 + PT 着色器编译只付一次，不再每用例各起一个 headless Edge。
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest
from render_testkit import start_panel_server, webgl_available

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

# 测试采样数：语义断言不吃采样数（噪点属观感范畴）；4 采样单帧 ~0.7s
_PT_TEST_SAMPLES = 4


def _bgr_to_hsv(bgr: tuple[int, int, int]) -> tuple[int, int, int]:
    pixel = np.array([[bgr]], dtype=np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


@pytest.fixture(scope="module")
def pt_renderer():
    """默认布局世界 + 面板服务 + 路径追踪 WebGLRenderer（低采样），module 级共享。

    #889：本文件原为函数级 async fixture，5 用例各自 launch 全新 headless Edge +
    PT 着色器编译（~20s/次；webgl_gpu 组串行，全量并发时占墙钟 ~115s/194s）——
    共享后浏览器 + 编译只付一次。用 sync fixture 内一次 ``asyncio.run`` 装配，
    不经过 pytest-asyncio 的 loop 机制（其 1.4 的 function 级测试 loop 无法承载
    async module fixture，实测第一个用例 worker 崩死，[gw0] node down）。预热必须
    在面板存活期间完成（浏览器启动时 page.goto 面板托管页），故装配与预热同在一个
    asyncio.run 内；此后渲染只走 browser.capture（工作线程 + page.evaluate，不再
    访问面板），面板任务随装配 loop 关闭而终止，无需单独 stop。共享渲染器有状态
    （lighting/腕部光），用例不得依赖新实例默认值：ambient/腕部光两用例已显式
    set；三个默认渲染用例在渲染前自行 set_lighting("default") +
    set_wrist_light(True)，自描述且顺序无关。wrist_light=True 对齐生产
    （runner 以 world.toolhead.light_on 为腕部光初值）。
    """
    import asyncio

    async def _assemble() -> tuple[object, WebGLRenderer]:
        world = default_world(seed=42)
        panel_url, _panel_task, _panel_server = await start_panel_server(world)
        renderer = WebGLRenderer(
            camera=VirtualCamera(),
            page_url=lambda: panel_url + "/capture.html",
            wrist_light=True,
            engine="pathtrace",
            pt_samples=_PT_TEST_SAMPLES,
        )
        await asyncio.to_thread(renderer.render_jpeg, world)  # 预热：浏览器 + 编译 + 变体预热
        return world, renderer

    world, renderer = asyncio.run(_assemble())
    yield world, renderer
    renderer.close()


@pytest.mark.asyncio
async def test_pt_render_shape_and_dtype(pt_renderer) -> None:
    """路径追踪 render 返回 3072×2048×3 uint8（与光栅同一出图契约）。"""
    import asyncio

    world, renderer = pt_renderer
    renderer.set_lighting("default")  # 共享渲染器先复位默认档（#889 module 级共享）
    renderer.set_wrist_light(True)  # 共享渲染器先复位腕部光（#889 module 级共享）
    image = await asyncio.to_thread(renderer.render, world)
    assert image.dtype == np.uint8
    assert image.shape == (CAMERA_HEIGHT, CAMERA_WIDTH, 3)


@pytest.mark.asyncio
async def test_pt_render_does_not_change_world_state(pt_renderer) -> None:
    """路径追踪渲染不改变世界状态（渲染只读，与光栅同一红线）。"""
    import asyncio

    world, renderer = pt_renderer
    renderer.set_lighting("default")  # 共享渲染器先复位默认档（#889 module 级共享）
    renderer.set_wrist_light(True)  # 共享渲染器先复位腕部光（#889 module 级共享）
    before = world.panel_view()
    await asyncio.to_thread(renderer.render, world)
    assert world.panel_view() == before


@pytest.mark.asyncio
async def test_pt_six_block_top_colors_in_thresholds(pt_renderer) -> None:
    """PT 照明下六色块顶面像素 HSV 仍落在检测管线对应色域（拟真不破好识别）。

    采样点与光栅版测试同一实现（块心 + 半边长投影）；低采样噪点经多点中位
    过滤（3×3 邻域中位）抑制——语义锁的是色域归属，不是单像素精确值。
    """
    import asyncio

    world, renderer = pt_renderer
    renderer.set_lighting("default")  # 共享渲染器先复位默认档（#889 module 级共享）
    renderer.set_wrist_light(True)  # 共享渲染器先复位腕部光（#889 module 级共享）
    image = await asyncio.to_thread(renderer.render, world)
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    for block in world.blocks:
        pose = world.block_pose(block)
        uv = camera.project(view, (pose.x, pose.y, pose.z + block.edge / 2.0))
        assert uv is not None, f"{block.color} 投影在近裁剪面后"
        u, v = round(uv[0]), round(uv[1])
        assert 0 < u < CAMERA_WIDTH - 1 and 0 < v < CAMERA_HEIGHT - 1, f"{block.color} 投影出画面 {(u, v)}"
        patch = image[v - 1 : v + 2, u - 1 : u + 2]
        bgr = tuple(int(c) for c in np.median(patch.reshape(-1, 3), axis=0))
        h, s, val = _bgr_to_hsv(bgr)
        ranges = DEFAULT_THRESHOLDS[block.color.value.upper()]
        assert any(r["H"][0] <= h <= r["H"][1] for r in ranges), f"{block.color} H={h} 不在色域"
        assert s >= min(r["S"][0] for r in ranges) - 5, f"{block.color} S={s} 过低"
        assert val >= min(r["V"][0] for r in ranges) - 5, f"{block.color} V={val} 过低"


@pytest.mark.asyncio
async def test_pt_ambient_only_darker_than_default(pt_renderer) -> None:
    """PT 下环境光档语义（#795 镜像）：ambient_only 平均亮度显著低于 default。

    腕部光两层都固定关（隔离环境光层变量）；保守阈值同光栅版（< 默认 × 0.5）。
    """
    import asyncio

    world, renderer = pt_renderer
    renderer.set_wrist_light(False)
    renderer.set_lighting("default")
    bright = await asyncio.to_thread(renderer.render, world)
    renderer.set_lighting("ambient_only")
    dark = await asyncio.to_thread(renderer.render, world)
    assert dark.mean() < bright.mean() * 0.5


@pytest.mark.asyncio
async def test_pt_wrist_light_toggle_changes_brightness(pt_renderer) -> None:
    """PT 下腕部光层语义（#795 镜像）：残余环境光下腕部光开/关亮度显著不同。

    同时锁正交性：环境档全程 ambient_only 不变，亮度差只能来自腕部光。
    保守阈值同光栅版（开 > 关 × 1.5）。
    """
    import asyncio

    world, renderer = pt_renderer
    renderer.set_lighting("ambient_only")
    renderer.set_wrist_light(True)
    lit = await asyncio.to_thread(renderer.render, world)
    renderer.set_wrist_light(False)
    unlit = await asyncio.to_thread(renderer.render, world)
    assert renderer.lighting == "ambient_only"  # 环境档未被腕部光切换影响
    assert lit.mean() > unlit.mean() * 1.5
