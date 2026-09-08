# SPDX-License-Identifier: Apache-2.0
"""路径追踪出图引擎语义测试（拟真渲染 2026-08-24，scene/pathtrace/；#923 快照
架构 + #908 Neutral tone mapping 回归；#926 收敛共享契约）。

业务断言（形状/无副作用/六色检测/双光源/材质/畸变）已收敛到共享契约
`tests/simulator/render/contract.py`（WebGL/OptiX 单一实现，#926）；本文件在
真实 headless Edge（pathtrace 引擎 + Neutral tone mapping）上执行共享契约——
锁"拟真 + tone map 不破好识别默认场景"红线。#948 修复按显式 renderOrder
固定面积主光→腕灯的 PT 灯纹理顺序，不再受每进程随机 UUID 影响。skipif 同
test_webgl_renderer.py 口径（tests/AGENTS.md 登记）。

测试采样数 16（与生产默认一致，配合降噪保证生产 ColorDetector 契约稳定，观感由
主会话人眼把关）；出图走生产 `CaptureService`，契约摆位由 `make_contract_rig`
提供；`pt_renderer` module 级共享（#889：浏览器启动 + PT 着色器编译只付一次）。
"""

from __future__ import annotations

import pytest
from render.contract import RendererContract, assert_renderer_contract, make_contract_rig
from render_testkit import (
    GRAIN_ANCHOR_VALUE,
    GRAIN_DELTA_VAR_RATIO_MAX,
    GRAIN_DELTA_VAR_RATIO_MIN,
    GRAIN_PATTERN_CORR_MIN,
    assert_card_quadrant_orientation,
    asymmetric_card_png,
    grain_anchor_metrics,
    hover_over_card,
    start_panel_server,
    webgl_available,
)

from simulator.config.mount import DEFAULT_EXPOSURE, DEFAULT_GRAIN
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
async def test_pt_renderer_contract(pt_renderer) -> None:
    """共享渲染契约（pathtrace 引擎 + Neutral tone mapping）：形状/无副作用/六色/
    双光源/材质/畸变六节（断言单一实现者在 contract.py，WebGL 与 OptiX 同一合同）。"""
    import asyncio

    world, state, capture = pt_renderer
    await asyncio.to_thread(
        assert_renderer_contract, capture, RendererContract(world=world, state=state, label="webgl/pathtrace")
    )


@pytest.mark.asyncio
async def test_pt_card_texture_orientation(pt_renderer) -> None:
    """任务卡纹理方向（#960 GPU 语义，pathtrace 引擎）：与 raster 测试共用同一
    四象限不对称 fixture 与摆位 helper（render_testkit 收敛，评审 M6）——PT 场景
    合并后材质贴图同样不镜像、不倒置（采样断言单一实现者
    render_testkit.assert_card_quadrant_orientation）。法兰挪到卡上方、结束前恢复
    契约摆位（顺序无关）。"""
    import asyncio

    world, _state, capture = pt_renderer
    original_pose = world.toolhead.flange
    try:
        hover_over_card(world, slot_index=1)
        world.set_card_image(1, asymmetric_card_png())
        image = await asyncio.to_thread(capture.render)
        assert_card_quadrant_orientation(image, world, slot_index=1, label="webgl/pathtrace/card")
    finally:
        world.move_flange(original_pose)


# 曝光增益语义锚（#1414，与 OptiX 侧同阈值口径）：接线语义断言——exposure 提升
# ⇒ 全图均值亮度显著提升（下界 1.25）；上界 2.2 仅作「非失控」卫生检查，**无
# 曲线前/后鉴别力**——「乘在 Neutral 曲线前」的唯一鉴别点是 JS 纯函数固定向量
# 变体（tone_map.test.mjs 0.36 vs 0.32），CUDA 侧由公式同构 + ×1.0f 构造恒等
# 保证。跨引擎不做像素 diff——两引擎着色模型不同、基线本非逐位一致（主代理裁决）。
_EXPOSURE_MEAN_MIN_RATIO = 1.25
_EXPOSURE_MEAN_MAX_RATIO = 2.2


@pytest.mark.asyncio
async def test_pt_exposure_gain_brightens_scene(pt_renderer) -> None:
    """通光量（#1414）进入路径追踪 tone map pass 的接线语义断言：exposure 2.0 vs
    1.0 全图均值显著提升（上界仅卫生检查，无曲线前后鉴别力——前置语义唯一鉴别点
    在 JS 纯函数固定向量变体 tone_map.test.mjs）。两条链（光栅/PT）共用
    createToneMapPass，PT 分支经 payload.exposure 逐帧传入 uniform；exposure=1.0
    恒等由 tone_map.test.mjs 固定向量锁定（纯函数层）。"""
    import asyncio

    _world, state, capture = pt_renderer
    state.set_exposure(1.0)
    try:
        mean_one = float((await asyncio.to_thread(capture.render)).mean())
        state.set_exposure(2.0)
        mean_two = float((await asyncio.to_thread(capture.render)).mean())
    finally:
        # 模块级 fixture 状态归位（同 grain 锚先例）：contract._reset_baseline 不覆盖
        # exposure，残留 2.0 会让「顺序无关」契约在用例重排/-k 子集下失真
        state.set_exposure(DEFAULT_EXPOSURE)
    ratio = mean_two / mean_one
    assert ratio > _EXPOSURE_MEAN_MIN_RATIO, (
        f"exposure 2.0 均值 {mean_two:.1f} 未显著亮于 1.0 的 {mean_one:.1f}"
        f"（ratio {ratio:.2f} ≤ {_EXPOSURE_MEAN_MIN_RATIO}）——曝光增益未进入 tone map pass"
    )
    assert ratio < _EXPOSURE_MEAN_MAX_RATIO, (
        f"exposure 2.0 均值提升异常过高：ratio {ratio:.2f} ≥ {_EXPOSURE_MEAN_MAX_RATIO}"
        f"（线性域 ×2 经 Neutral 曲线压缩后全图均值提升应显著低于 2 倍）"
    )


# 出图颗粒语义锚（#1419，与 OptiX 侧同实现同阈值——render_testkit 单一实现）：
# 接线语义断言——grain 0.02 vs 0 最平块 Δ方差落入实测推导带（块方差统计口径，
# 非逐像素 diff）；两帧同参数差图相关锁固定模式。WebGL 侧加噪点 = finish pass
# （tone map 后线性域，畸变 warp 前），payload.grain 逐帧 uniform 下发
# （post.test.mjs 参数化锁定）；grain=0 直通由 GLSL +=0 恒等（均匀噪声幅零）与
# 既有契约回归锁定。
@pytest.mark.asyncio
async def test_pt_grain_block_variance_anchor(pt_renderer) -> None:
    """出图颗粒（#1419）进入路径追踪 finish pass 的接线语义断言：Δ块方差与
    亮度自适应期望比值在带宽内（未进链 ⇒ ≈0；失控 ⇒ 超上界）+ 固定模式相关
    显著为正。"""
    import asyncio

    _world, state, capture = pt_renderer
    # 模块级 fixture 状态归位（防御性重设——exposure 残留会改变块亮度/饱和钳位
    # 进而带偏方差期望，本锚自带归位与恢复）
    state.set_exposure(1.0)
    state.set_grain(0.0)
    img_off = await asyncio.to_thread(capture.render)
    state.set_grain(GRAIN_ANCHOR_VALUE)
    try:
        img_on_a = await asyncio.to_thread(capture.render)
        img_on_b = await asyncio.to_thread(capture.render)
    finally:
        state.set_exposure(DEFAULT_EXPOSURE)
        state.set_grain(DEFAULT_GRAIN)  # 恢复默认，模块级 fixture 不污染后续用例
    delta_var, expected_var, pattern_corr = grain_anchor_metrics(img_off, img_on_a, img_on_b)
    ratio = delta_var / expected_var
    assert GRAIN_DELTA_VAR_RATIO_MIN < ratio < GRAIN_DELTA_VAR_RATIO_MAX, (
        f"grain {GRAIN_ANCHOR_VALUE} vs 0 Δ块方差 {delta_var:.2f} DN² 与亮度自适应期望 "
        f"{expected_var:.2f} DN² 比值 {ratio:.2f} 超出带 ({GRAIN_DELTA_VAR_RATIO_MIN}, "
        f"{GRAIN_DELTA_VAR_RATIO_MAX})——颗粒未进入 finish pass 或幅度失控"
    )
    assert pattern_corr > GRAIN_PATTERN_CORR_MIN, (
        f"两帧差图相关 {pattern_corr:.2f} ≤ {GRAIN_PATTERN_CORR_MIN}——颗粒非固定模式（逐帧随机）"
    )
