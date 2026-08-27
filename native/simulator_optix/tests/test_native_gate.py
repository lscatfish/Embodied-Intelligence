"""原生验证闸（#924）：仅在已安装 native wheel 的环境运行，无 wheel 自动跳过。

覆盖票面验收项：wheel 导入不要求 CUDA_PATH（本文件在普通 PATH 下运行）、
probe_runtime 结构、environment 构建信息、四档输出 3072x2048 BGR uint8、
BGR 通道序、close 幂等与关闭后报错、prepare/close 循环、双实例无全局串扰。
（六色 6/6 与 <=200ms 稳态门槛由 tools/optix_probe benchmark harness 测量。）
"""

import math

import pytest

pytest.importorskip("simulator_optix._native", reason="native wheel 未安装（原生验证闸专用测试）")

from simulator_optix import NativeRenderer, probe_runtime  # noqa: E402
from simulator_optix.desc import (  # noqa: E402
    AreaLightDesc,
    CameraDesc,
    FrameDesc,
    InstanceDesc,
    MaterialDesc,
    MeshDesc,
    StaticSceneDesc,
)
from simulator_optix.profiles import PROFILES  # noqa: E402

# 视口对准 z=0 平面、边长 1 的红色四边形（2 三角形面汤）
_QUAD = (
    (-0.5, -0.5, 0.0),
    (0.5, -0.5, 0.0),
    (0.5, 0.5, 0.0),
    (-0.5, -0.5, 0.0),
    (0.5, 0.5, 0.0),
    (-0.5, 0.5, 0.0),
)
_IDENTITY12 = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)


def _scene() -> StaticSceneDesc:
    return StaticSceneDesc(
        meshes=(MeshDesc("quad", _QUAD),),
        materials=(MaterialDesc("red", (0.85, 0.05, 0.05)),),
    )


def _camera(z: float = 2.0, aspect: float = 1.5) -> CameraDesc:
    tan_half = math.tan(math.radians(26.0))
    return CameraDesc(
        eye=(0.0, 0.0, z),
        u=(tan_half * aspect, 0.0, 0.0),
        v=(0.0, -tan_half, 0.0),
        w=(0.0, 0.0, -1.0),
    )


def _frame() -> FrameDesc:
    return FrameDesc(
        instances=(InstanceDesc("quad", "red", _IDENTITY12),),
        camera=_camera(),
        key_light=AreaLightDesc(
            corner=(-0.4, -0.4, 1.5),
            edge_u=(0.8, 0.0, 0.0),
            edge_v=(0.0, 0.8, 0.0),
            normal=(0.0, 0.0, -1.0),
            emission=(6.5, 6.5, 6.5),
        ),
        wrist_position=(0.05, 0.05, 1.9),
        wrist_emission=(0.018, 0.017, 0.015),
        wrist_on=True,
        environment_bottom=(0.468, 0.494, 0.533),
        environment_top=(0.598, 0.611, 0.65),
    )


def test_probe_runtime_reports_structured_capability():
    probe = probe_runtime()
    assert set(probe) == {
        "available",
        "gpu",
        "cuda_runtime",
        "cuda_driver_api",
        "compute_capability",
        "optix",
        "reason",
    }
    # 原生闸只在本机（RTX 5060 Laptop / sm_120）运行，能力必须可用
    assert probe["available"] is True
    assert probe["compute_capability"] == "12.0"
    assert probe["optix"] == "9.1.0"
    assert probe["reason"] == ""
    assert "RTX" in probe["gpu"] or "NVIDIA" in probe["gpu"]


def _renderer(profile: str) -> NativeRenderer:
    renderer = NativeRenderer(profile)
    renderer.prepare(_scene())
    return renderer


def test_environment_keys_and_msvc_build_info():
    renderer = _renderer("quality")
    try:
        environment = renderer.environment()
        assert {"gpu", "cuda_runtime", "cuda_driver_api", "optix", "cuda_architecture", "msvc", "nis"} <= set(
            environment
        )
        assert environment["cuda_architecture"] == "sm_120"
        assert environment["optix"] == "9.1.0"
        assert environment["msvc"].startswith("19.")
    finally:
        renderer.close()


def test_four_profiles_render_bgr_3072x2048():
    for profile in PROFILES:
        renderer = _renderer(profile.name)
        try:
            result = renderer.render_frame(_frame())
            assert result.image.shape == (2048, 3072, 3), profile.name
            assert result.image.dtype.name == "uint8", profile.name
            assert int(result.image.max()) > 0, profile.name
            assert "render" in result.timings_ms and "denoise" in result.timings_ms
        finally:
            renderer.close()


def test_output_channel_order_is_bgr():
    renderer = _renderer("quality")
    try:
        result = renderer.render_frame(_frame())
        # 红色四边形铺满画面主体：BGR 序下红在最后一个通道
        means = result.image.reshape(-1, 3).mean(axis=0)
        assert means[2] > means[0] + 20.0, f"期望 BGR（红主导末通道），得到通道均值 {means}"
    finally:
        renderer.close()


def test_close_is_idempotent_and_methods_fail_after_close():
    renderer = _renderer("performance")
    renderer.close()
    renderer.close()  # 幂等
    with pytest.raises(RuntimeError, match="已 close"):
        renderer.prepare(_scene())
    with pytest.raises(RuntimeError, match="已 close"):
        renderer.render_frame(_frame())


def test_render_before_prepare_fails():
    renderer = NativeRenderer("performance")
    try:
        with pytest.raises(RuntimeError, match="先 prepare"):
            renderer.render_frame(_frame())
    finally:
        renderer.close()


def test_prepare_close_cycles_reuse_cleanly():
    # 两轮完整生命周期（新建实例 prepare/render/close），验证资源完整释放不串扰
    for _ in range(2):
        renderer = _renderer("balanced")
        try:
            result = renderer.render_frame(_frame())
            assert result.image.shape == (2048, 3072, 3)
        finally:
            renderer.close()


def test_two_instances_render_identical_frames():
    # 同场景同帧在两个实例上渲染：帧计数与 RNG 种子一致 → 逐位一致（无全局状态串扰）
    first = _renderer("performance")
    second = _renderer("performance")
    try:
        image_a = first.render_frame(_frame()).image
        image_b = second.render_frame(_frame()).image
        assert (image_a == image_b).all()
    finally:
        first.close()
        second.close()
