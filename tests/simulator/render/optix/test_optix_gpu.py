# SPDX-License-Identifier: Apache-2.0
"""OptiX 真实 GPU 契约与四档性能矩阵（#926 自动业务契约闸 / 性能闸；#961 定稿）。

`optix_available()` skipif：wheel 未装 / 无 sm_120 GPU 等环境跳过（tests/AGENTS.md
登记）；wheel 已装但损坏时 optix_available 抛 SimulatorError → 收集错误显式失败
（后端故障不静默，ADR 0025 决策 2）。optix_gpu marker + xdist_group("render_gpu")
（与 WebGL GPU 测试同组串行，两 adapter 不并发抢独显，#926）——快速通道
`-m "not webgl_gpu and not optix_gpu"`。

- `test_optix_renderer_contract`：共享契约（tests/simulator/render/contract.py
  七节：形状/无副作用/六色/双光源/材质/畸变/任务卡纹理）在 quality 档真实
  adapter 上执行——含 #926 畸变后处理与 #955 任务卡纹理方向节；
- `test_optix_key_light_actually_lights_scene`（#990）：主光存在性回归闸——
  default vs sun_off（主光归零对照档）均值差显著，锁死 #925 引入的法线反向
  （主光恒灭）回归；OptiX 专属（WebGL PT 的 IBL 占比使均值差无区分度）；
- `test_optix_perf_matrix`：performance/balanced/quality/full_resolution 四档各
  「预热 3 + 正式 30」帧，Python `SceneRenderer.render()` 入口（快照→desc 转换 +
  native 出图）到 BGR host buffer 可读的统一红线 mean ≤200ms / P95 ≤220ms
  （#961：full_resolution 是 auto 首选默认档，不再「只记录」；JPEG/TCP 不计）。
  帧间微移法兰（±1mm）触发逐帧实例更新——对拍真实 CAPTURE 节奏（每次拍照位姿
  不同）；首次启动/prepare/首个业务帧/IAS update 分段细化测量归
  tools/optix_probe/benchmark.py（分段不混入红线）。
- `test_full_resolution_textured_steady` / `test_full_resolution_texture_ab_swap`
  （#955→#961）：full_resolution 档纹理帧性能——稳态连续 30 帧 mean ≤200/
  P95 ≤220ms；30 帧 A/B 换图交替 P95 ≤220ms（换图成本计入 render() 红线，不做
  未计时旁路），texture_upload 分段记录。
"""

from __future__ import annotations

import time

import numpy as np
import pytest
from render.contract import RendererContract, assert_renderer_contract, make_contract_rig
from render_testkit import (
    GRAIN_ANCHOR_VALUE,
    GRAIN_DELTA_VAR_RATIO_MAX,
    GRAIN_DELTA_VAR_RATIO_MIN,
    GRAIN_PATTERN_CORR_MIN,
    asymmetric_card_png,
    grain_anchor_metrics,
    make_render_state,
    uniform_card_png,
)

from robot_protocol.pose import RobotPose
from simulator.config.mount import (
    DEFAULT_EXPOSURE,
    DEFAULT_GRAIN,
    DEFAULT_LIGHTING,
    LightingDefinition,
    LightingPresetSpec,
    SunLightSpec,
)
from simulator.render.camera import VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.optix.available import optix_available
from simulator.render.optix.renderer import OptixRenderer
from simulator.world.spring import FLANGE_DOWN_QUATERNION
from simulator.world.world import SimWorld

pytestmark = [
    pytest.mark.skipif(
        not optix_available().available,
        reason="OptiX 出图需 optix extra wheel + sm_120 GPU（未装/无 GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试（WebGL/OptiX）同组串行：两 adapter 并发抢独显互相拖超时（#926 统一 render_gpu 组）
    pytest.mark.optix_gpu,  # GPU 串行组标记（#926）：解锁 `-m "not webgl_gpu and not optix_gpu"` 快速通道
]

# 性能矩阵（#961 定稿：四档全进矩阵，full_resolution 是 auto 首选默认档）
_PERF_PROFILES = ("performance", "balanced", "quality", "full_resolution")
_WARMUP_FRAMES = 3
_MEASURE_FRAMES = 30
_RED_LINE_MS = 200.0
# P95 红线（#961 统一口径：四档 mean ≤200ms / P95 ≤220ms）
_RED_LINE_P95_MS = 220.0
# full_resolution 档纹理闸（#955 spec → #961 改名）：连续帧 mean/P95 与换纹理帧上限
_TEXTURE_MEAN_MS = 200.0
_TEXTURE_P95_MS = 220.0
# 帧间微移量（米）：逐帧实例更新（IAS）对拍真实 CAPTURE 节奏
_FRAME_JITTER_M = 0.001


@pytest.fixture(scope="module")
def optix_capture():
    """契约摆位世界 + quality 档 OptixRenderer + 全分辨率出图服务，module 级共享
    （native prepare ~百毫秒量级 + 预热帧只付一次；契约每节自复位基态）。"""
    world, state = make_contract_rig()
    capture = CaptureService(world, state, VirtualCamera(), OptixRenderer("quality"))
    capture.prepare()
    yield world, state, capture
    capture.close()


def test_optix_renderer_contract(optix_capture) -> None:
    """共享渲染契约（OptiX quality 档）：与 WebGL raster/pathtrace 同一合同
    （断言单一实现在 contract.py，#926 双闸对拍）。"""
    world, state, capture = optix_capture
    assert_renderer_contract(capture, RendererContract(world=world, state=state, label="optix/quality"))


# 主光存在性回归闸（#990）：default vs sun_off 全图均值最小差（0-255 像素域）。
# 实测（RTX 5060 Laptop，quality 档契约摆位）：修复后 delta≈7.7；主光恒灭
# （#925~#990 潜伏的法线反向 bug）时两档同图，delta≈0（蒙特卡洛噪声级）。
_KEY_LIGHT_MIN_MEAN_DELTA = 3.0


def _sun_off_lighting() -> LightingDefinition:
    """契约光照定义：生产默认表 + `sun_off` 对照档（default 拷贝、主光归零）——
    把主光隔离成唯一变量（环境光层与 default 逐字一致）。"""
    default = DEFAULT_LIGHTING.presets["default"]
    sun_off = LightingPresetSpec(
        ambient=default.ambient,
        sun=SunLightSpec(
            color=default.sun.color,
            intensity=0.0,
            position=default.sun.position,
            target=default.sun.target,
            cast_shadow=False,
        ),
    )
    return LightingDefinition(
        presets={**DEFAULT_LIGHTING.presets, "sun_off": sun_off},
        wrist=DEFAULT_LIGHTING.wrist,
        shadow=DEFAULT_LIGHTING.shadow,
        pathtrace=DEFAULT_LIGHTING.pathtrace,
    )


def test_optix_key_light_actually_lights_scene() -> None:
    """主光存在性回归闸（#990）：同环境光下 default（腕部光关）vs sun_off
    （主光归零对照档）全图均值差显著。

    盲区教训：共享契约的相对语义断言（环境档比率/腕部光比率/色域命中）在
    「主光恒灭」下全绿——#925 引入的主光法线反向（法线朝天、台面落在发光面
    背面）潜伏至 #961 auto 切默认才暴露。OptiX 专属而非进共享契约：WebGL PT
    的 IBL 环境占比大（default/sun_off 均值差实测 <1，无区分度），三后端
    无法共用阈值；主光在 OptiX 出图的贡献占比大（实测 delta≈7.7），此闸有效。
    """
    world, _ = make_contract_rig()
    state = make_render_state(lighting=_sun_off_lighting())
    capture = CaptureService(world, state, VirtualCamera(), OptixRenderer("quality"))
    capture.prepare()
    try:
        world.toolhead.light_on = False  # 隔离腕部光变量，只留环境层+主光
        state.set_lighting("default")
        with_sun = float(capture.render().mean())
        state.set_lighting("sun_off")
        without_sun = float(capture.render().mean())
    finally:
        capture.close()
    assert with_sun > without_sun + _KEY_LIGHT_MIN_MEAN_DELTA, (
        f"default（腕部光关）均值 {with_sun:.1f} vs sun_off {without_sun:.1f} 差异不足 "
        f"{_KEY_LIGHT_MIN_MEAN_DELTA}——主光未实际照亮场景（#990 回归：检查 "
        f"render/optix/params.py _key_light_desc 的面法线方向）"
    )


# 曝光增益语义锚（#1414）：接线语义断言——exposure 提升 ⇒ 全图均值亮度显著提升
# （下界 1.25，暴露「exposure 未进入后处理链」的断线）；上界 2.2 仅作「非失控」
# 卫生检查（线性域 ×2 经 Neutral 曲线压缩后均值提升显著低于 2 倍），**无曲线
# 前/后鉴别力**（错误的曲线后乘实现也在该窗口内）——「乘在 Neutral 曲线前」的
# 唯一鉴别点是 JS 纯函数固定向量变体（tone_map.test.mjs 0.36 vs 0.32），CUDA 侧
# 由公式同构 + ×1.0f 构造恒等保证。跨引擎不做像素 diff——两引擎着色模型不同，
# 基线本非逐位一致（主代理裁决）。
_EXPOSURE_MEAN_MIN_RATIO = 1.25
_EXPOSURE_MEAN_MAX_RATIO = 2.2


def test_optix_exposure_gain_brightens_scene() -> None:
    """通光量（#1414）进入 OptiX 后处理的接线语义断言：exposure 2.0 vs 1.0 全图
    均值显著提升（上界仅卫生检查，无曲线前后鉴别力——前置语义唯一鉴别点在 JS
    纯函数固定向量变体 tone_map.test.mjs）。exposure=1.0 是默认恒等档——内核以
    ×1.0f 直通（fminf(c·1,10) == fminf(c,10)），与现状逐位一致由构造保证（JS
    纯函数 1.0 恒等由 tone_map.test.mjs 固定向量锁定）。
    """
    world, state = make_contract_rig()
    camera = VirtualCamera()
    capture = CaptureService(world, state, camera, OptixRenderer("quality"))
    capture.prepare()
    try:
        state.set_exposure(1.0)
        mean_one = float(capture.render().mean())
        state.set_exposure(2.0)
        mean_two = float(capture.render().mean())
    finally:
        capture.close()
    ratio = mean_two / mean_one
    assert ratio > _EXPOSURE_MEAN_MIN_RATIO, (
        f"exposure 2.0 均值 {mean_two:.1f} 未显著亮于 1.0 的 {mean_one:.1f}"
        f"（ratio {ratio:.2f} ≤ {_EXPOSURE_MEAN_MIN_RATIO}）——曝光增益未进入后处理链"
    )
    assert ratio < _EXPOSURE_MEAN_MAX_RATIO, (
        f"exposure 2.0 均值提升异常过高：ratio {ratio:.2f} ≥ {_EXPOSURE_MEAN_MAX_RATIO}"
        f"（线性域 ×2 经 Neutral 曲线压缩后全图均值提升应显著低于 2 倍）"
    )


def _jitter_pose(world: SimWorld, step: int) -> RobotPose:
    """法兰微移 ±1mm（x/y/z 交替）：每帧实例变换不同，触发逐帧 IAS 更新。"""
    flange = world.toolhead.flange
    delta = _FRAME_JITTER_M * (1 if step % 2 == 0 else -1)
    return RobotPose(
        x=flange.x + delta,
        y=flange.y,
        z=flange.z + delta,
        qw=FLANGE_DOWN_QUATERNION[0],
        qx=FLANGE_DOWN_QUATERNION[1],
        qy=FLANGE_DOWN_QUATERNION[2],
        qz=FLANGE_DOWN_QUATERNION[3],
    )


def test_optix_perf_matrix() -> None:
    """四档性能矩阵：每档「预热 3 + 正式 30」帧，render() 入口 mean ≤200/P95 ≤220ms。

    快照组装在计时外（红线口径 = SceneRenderer.render() 入口 → BGR host buffer
    可读）；首个业务帧单独记录不作红线（冷启动不混入）；分段细化（首次启动/
    prepare/IAS）归 tools/optix_probe/benchmark.py。
    """
    world, state = make_contract_rig()
    camera = VirtualCamera()
    for profile in _PERF_PROFILES:
        cold_start = time.perf_counter()
        renderer = OptixRenderer(profile)
        cold_ms = (time.perf_counter() - cold_start) * 1000.0
        try:
            prepare_start = time.perf_counter()
            renderer.prepare(state.snapshot(world, camera))
            prepare_ms = (time.perf_counter() - prepare_start) * 1000.0

            for index in range(_WARMUP_FRAMES):
                world.move_flange(_jitter_pose(world, index))
                renderer.render(state.snapshot(world, camera))

            walls: list[float] = []
            first_business_ms = 0.0
            for index in range(_MEASURE_FRAMES):
                world.move_flange(_jitter_pose(world, _WARMUP_FRAMES + index))
                snapshot = state.snapshot(world, camera)
                started = time.perf_counter()
                renderer.render(snapshot)
                wall_ms = (time.perf_counter() - started) * 1000.0
                if index == 0:
                    first_business_ms = wall_ms
                walls.append(wall_ms)

            samples = np.asarray(walls, dtype=np.float64)
            mean_ms = float(samples.mean())
            p95_ms = float(np.percentile(samples, 95))
            assert mean_ms <= _RED_LINE_MS and p95_ms <= _RED_LINE_P95_MS, (
                f"optix/{profile} 预热后 {_MEASURE_FRAMES} 帧 mean={mean_ms:.1f}ms "
                f"P95={p95_ms:.1f}ms 超红线 {_RED_LINE_MS:.0f}/{_RED_LINE_P95_MS:.0f}ms"
                f"（首次启动 {cold_ms:.0f}ms / prepare {prepare_ms:.0f}ms / "
                f"首个业务帧 {first_business_ms:.1f}ms 均在红线外）"
            )
        finally:
            renderer.close()


def _full_resolution_texture_rig():
    """full_resolution 档纹理闸摆位：卡 1 上传不对称图 + 法兰悬停卡正上方（方向可复检）。"""
    from render_testkit import hover_over_card

    world, state = make_contract_rig()
    world.set_card_image(1, asymmetric_card_png())
    hover_over_card(world, 1)
    return world, state


def test_full_resolution_textured_steady() -> None:
    """full_resolution 档（auto 首选默认档，#961）纹理连续 30 帧：mean ≤200 / P95 ≤220ms。

    纹理内容全程不变（零像素传输路径）+ 法兰微移触发逐帧 IAS——对拍真实 CAPTURE：
    稳态渲染不吃纹理链开销。
    """
    world, state = _full_resolution_texture_rig()
    camera = VirtualCamera()
    renderer = OptixRenderer("full_resolution")
    try:
        renderer.prepare(state.snapshot(world, camera))
        for index in range(_WARMUP_FRAMES):
            world.move_flange(_jitter_pose(world, index))
            renderer.render(state.snapshot(world, camera))
        walls = []
        for index in range(_MEASURE_FRAMES):
            world.move_flange(_jitter_pose(world, _WARMUP_FRAMES + index))
            snapshot = state.snapshot(world, camera)
            started = time.perf_counter()
            renderer.render(snapshot)
            walls.append((time.perf_counter() - started) * 1000.0)
        samples = np.asarray(walls, dtype=np.float64)
        mean_ms, p95_ms = float(samples.mean()), float(np.percentile(samples, 95))
        assert mean_ms <= _TEXTURE_MEAN_MS and p95_ms <= _TEXTURE_P95_MS, (
            f"optix/full_resolution 纹理稳态 30 帧 mean={mean_ms:.1f}ms P95={p95_ms:.1f}ms "
            f"超线 {_TEXTURE_MEAN_MS:.0f}/{_TEXTURE_P95_MS:.0f}ms"
        )
    finally:
        renderer.close()


def test_full_resolution_texture_ab_swap() -> None:
    """full_resolution 档 30 帧 A/B 纹理交替：每帧换图，P95 ≤220ms。

    每帧 set_card_image 换 A/B 两图 → 每帧都有 texture_upload 分段（换图成本计入
    render() 红线，无未计时旁路）；分段耗时附在断言消息供回归对照。
    """
    world, state = _full_resolution_texture_rig()
    camera = VirtualCamera()
    texture_a = asymmetric_card_png()
    texture_b = uniform_card_png((160, 32, 240))
    renderer = OptixRenderer("full_resolution")
    try:
        renderer.prepare(state.snapshot(world, camera))
        for index in range(_WARMUP_FRAMES):  # 预热 3 帧（A→B→A，含换图路径本身）
            world.set_card_image(1, texture_a if index % 2 == 0 else texture_b)
            renderer.render(state.snapshot(world, camera))
        walls = []
        for index in range(_MEASURE_FRAMES):
            world.set_card_image(1, texture_a if index % 2 == 0 else texture_b)
            snapshot = state.snapshot(world, camera)
            started = time.perf_counter()
            renderer.render(snapshot)
            walls.append((time.perf_counter() - started) * 1000.0)
        samples = np.asarray(walls, dtype=np.float64)
        p95_ms = float(np.percentile(samples, 95))
        worst_ms = float(samples.max())
        assert p95_ms <= _TEXTURE_P95_MS, (
            f"optix/full_resolution 换图交替 30 帧 P95={p95_ms:.1f}ms 超线 {_TEXTURE_P95_MS:.0f}ms"
            f"（最差帧 {worst_ms:.1f}ms；texture_upload 分段存在性由原生闸 test_native_gate 锁定）"
        )
    finally:
        renderer.close()


# 出图颗粒语义锚（#1419，与 WebGL PT 侧同实现同阈值）：接线语义断言——grain
# 0.02 vs 0 最平块 Δ方差落入实测推导带（块方差统计口径，非逐像素 diff）；两帧
# 同参数差图相关锁固定模式（同坐标同值、帧间不闪）。加噪点选型（issue 裁决落
# #1419 评论）：最终内核（NIS/BGR）输出分辨率、量化前——NIS 档渲染分辨率低于
# 输出分辨率，tone_map 内核加噪会被 NIS 滤波平滑；内核内 sRGB→oetf_inv→线性域
# 加噪→oetf 与 WebGL finish.js 同语义同点；grain=0 分支整段跳过保像素级不变
# （构造保证 + 既有契约回归锁定）。
def test_optix_grain_block_variance_anchor(optix_capture) -> None:
    """出图颗粒（#1419）进入 OptiX 后处理的接线语义断言：Δ块方差与亮度自适应
    期望比值在带宽内（未进链 ⇒ ≈0；失控 ⇒ 超上界）+ 固定模式相关显著为正。"""
    _world, state, capture = optix_capture
    # 模块级 fixture 状态归位（同文件曝光锚等用例不恢复运行态——exposure 残留
    # 会改变块亮度/饱和钳位进而带偏方差期望，本锚自带归位与恢复）
    state.set_exposure(1.0)
    state.set_grain(0.0)
    img_off = capture.render()
    state.set_grain(GRAIN_ANCHOR_VALUE)
    try:
        img_on_a = capture.render()
        img_on_b = capture.render()
    finally:
        state.set_exposure(DEFAULT_EXPOSURE)
        state.set_grain(DEFAULT_GRAIN)  # 恢复默认，模块级 fixture 不污染后续用例
    delta_var, expected_var, pattern_corr = grain_anchor_metrics(img_off, img_on_a, img_on_b)
    ratio = delta_var / expected_var
    assert GRAIN_DELTA_VAR_RATIO_MIN < ratio < GRAIN_DELTA_VAR_RATIO_MAX, (
        f"grain {GRAIN_ANCHOR_VALUE} vs 0 Δ块方差 {delta_var:.2f} DN² 与亮度自适应期望 "
        f"{expected_var:.2f} DN² 比值 {ratio:.2f} 超出带 ({GRAIN_DELTA_VAR_RATIO_MIN}, "
        f"{GRAIN_DELTA_VAR_RATIO_MAX})——颗粒未进入后处理链或幅度失控"
    )
    assert pattern_corr > GRAIN_PATTERN_CORR_MIN, (
        f"两帧差图相关 {pattern_corr:.2f} ≤ {GRAIN_PATTERN_CORR_MIN}——颗粒非固定模式（逐帧随机）"
    )
