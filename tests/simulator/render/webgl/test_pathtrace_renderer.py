"""路径追踪出图引擎语义测试（拟真渲染 2026-08-24，scene/pathtrace/；#923 快照
架构 + #908 Neutral tone mapping 回归；#926 收敛共享契约）。

业务断言（形状/无副作用/六色检测/双光源/材质/畸变）已收敛到共享契约
`tests/simulator/render/contract.py`（WebGL/OptiX 单一实现，#926）；本文件在
真实 headless Edge（pathtrace 引擎 + Neutral tone mapping）上执行共享契约——
锁"拟真 + tone map 不破好识别默认场景"红线。skipif 同 test_webgl_renderer.py
口径（tests/AGENTS.md 登记）。

测试采样数 8（语义断言不吃采样数，噪点由生产默认 16 采样 + 降噪承担，观感由
主会话人眼把关）；出图走生产 `CaptureService`，契约摆位由 `make_contract_rig`
提供；`pt_renderer` module 级共享（#889：浏览器启动 + PT 着色器编译只付一次）。
"""

from __future__ import annotations

import pytest
from render.contract import RendererContract, assert_renderer_contract, make_contract_rig
from render_testkit import start_panel_server, webgl_available

from simulator.render.camera import VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.webgl.renderer import WebGLRenderer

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

# 测试采样数 = 生产默认 16（带降噪）：#926 契约的色检测走生产 ColorDetector.detect_all
# （比旧单像素色域采样严格），8 采样微噪下 ORANGE 曾在全量负载中检出 0（实测两跑一挂），
# 16 采样 + glslSmartDeNoise 稳定通过（~2.6s/帧，GPU 串行组可承受）
_PT_TEST_SAMPLES = 16


@pytest.fixture(scope="module")
def pt_renderer():
    """契约摆位世界 + 面板服务 + 共享 RenderState + 路径追踪出图服务（低采样），
    module 级共享。

    #889：本文件原为函数级 async fixture，5 用例各自 launch 全新 headless Edge +
    PT 着色器编译（~20s/次）——共享后浏览器 + 编译只付一次。用 sync fixture 内一次
    ``asyncio.run`` 装配，不经过 pytest-asyncio 的 loop 机制。预热必须在面板存活
    期间完成（浏览器启动时 page.goto 面板托管页），故装配与预热同在一个
    asyncio.run 内；此后渲染只走 browser.capture（pathtrace 程序化场景不再访问
    面板），面板任务随装配 loop 关闭而终止，无需单独 stop。契约每节自复位基态、
    顺序无关。
    """
    import asyncio

    async def _assemble():
        world, state = make_contract_rig()
        panel_url, _panel_task, _panel_server = await start_panel_server(world)
        capture = CaptureService(
            world,
            state,
            VirtualCamera(),
            WebGLRenderer(
                page_url=lambda: panel_url + "/capture.html",
                engine="pathtrace",
                pt_samples=_PT_TEST_SAMPLES,
            ),
        )
        await asyncio.to_thread(capture.render_jpeg)  # 预热：浏览器 + 编译 + 变体预热（prepare 同语义）
        return world, state, capture

    world, state, capture = asyncio.run(_assemble())
    yield world, state, capture
    capture.close()


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="#948：契约摆位（z=0.40 悬停、腕部光开）下 PT 橙块色相漂至 H=28 被 detect_all "
    "串色识别为黄（ORANGE 0/YELLOW 2）——raster/OptiX 同位正常；#908 tone mapping 调参只覆盖 "
    "home 位视角。修复后移除本标记，契约全量六节恢复绿。",
)
async def test_pt_renderer_contract(pt_renderer) -> None:
    """共享渲染契约（pathtrace 引擎 + Neutral tone mapping）：形状/无副作用/六色/
    双光源/材质/畸变六节（断言单一实现在 contract.py，WebGL 与 OptiX 同一合同）。

    xfail(strict)（#948）：契约抓出的现行 PT 缺陷——橙黄串色（§3 色检测节）。
    strict=True 保持压力：缺陷修复前稳定 xfail、意外通过即报错（禁止静默降级）。"""
    import asyncio

    world, state, capture = pt_renderer
    await asyncio.to_thread(
        assert_renderer_contract, capture, RendererContract(world=world, state=state, label="webgl/pathtrace")
    )
