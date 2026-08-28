"""原生验证闸（#924）：仅在已安装 native wheel 的环境运行，无 wheel 自动跳过。

覆盖票面验收项：wheel 导入不要求 CUDA_PATH（本文件在普通 PATH 下运行）、
probe_runtime 结构、environment 构建信息、四档输出 3072x2048 BGR uint8、
BGR 通道序、close 幂等与关闭后报错、prepare/close 循环、双实例无全局串扰、
任务卡纹理方向/增量热更新/timing 分段（#955）。
（六色 6/6 与 <=200ms 稳态门槛由 tools/optix_probe benchmark harness 测量。）
"""

import hashlib
import math

import numpy as np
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
    TextureDesc,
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
# 同拓扑的 UV（PlaneGeometry 约定：uv(0,0)=左下、uv(1,1)=右上，#955）
_QUAD_UV = (
    (0.0, 0.0),
    (1.0, 0.0),
    (1.0, 1.0),
    (0.0, 0.0),
    (1.0, 1.0),
    (0.0, 1.0),
)
_IDENTITY12 = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)
# 无 UV 三角面汤（36 顶点；实例级 UV 校验只关心"网格无 texcoords"）
_TRIANGLE_SOUP = _QUAD * 12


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


def _frame(material: str = "red") -> FrameDesc:
    return FrameDesc(
        instances=(InstanceDesc("quad", material, _IDENTITY12),),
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


# ---------- 任务卡纹理（#955）：方向 / 增量热更新 / timing 分段 ----------


def _asymmetric_rgb8(size: int = 32) -> tuple[bytes, int, int]:
    """方向不对称纹理（RGB8）：左上红、右上绿、左下蓝、右下黄 + 中心黑带上缘白线
    （spec 验收 fixture 组成；旋转/镜像后不等价，中心条供人眼并排检查）。"""
    half = size // 2
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:half, :half] = (255, 0, 0)  # 左上（uv(0,1)，图像行 0）
    image[:half, half:] = (0, 255, 0)  # 右上
    image[half:, :half] = (0, 0, 255)  # 左下
    image[half:, half:] = (255, 255, 0)  # 右下
    band = 2
    image[half - band : half + band, size // 4 : 3 * size // 4] = (0, 0, 0)
    image[half - band : half - band + 1, size // 4 : 3 * size // 4] = (255, 255, 255)
    return image.tobytes(), size, size


def _fingerprint(rgb8: bytes) -> str:
    return hashlib.sha256(rgb8).hexdigest()


def _textured_scene() -> StaticSceneDesc:
    return StaticSceneDesc(
        meshes=(MeshDesc("quad", _QUAD, texcoords=_QUAD_UV),),
        materials=(MaterialDesc("card", (1.0, 1.0, 1.0), texture_id="card/1"),),
    )


def _texture_renderer(profile: str = "performance") -> NativeRenderer:
    renderer = NativeRenderer(profile)
    renderer.prepare(_textured_scene())
    return renderer


def _median_bgr(image: np.ndarray, x: float, y: float) -> tuple[float, float, float]:
    patch = image[round(y) - 2 : round(y) + 3, round(x) - 2 : round(x) + 3].reshape(-1, 3)
    blue, green, red = (float(c) for c in np.median(patch, axis=0))
    return (red, green, blue)


def _quad_point_pixel(x: float, y: float, width: int, height: int) -> tuple[float, float]:
    """quad 面上点 (x, y, z=0) 的投影像素（_camera 几何正算：sx/sy → 像素）。

    相机 u=(tan_half·aspect, 0, 0)、v=(0, −tan_half, 0)、eye z=2——sy 与世界 y
    反号（屏幕 y 向下）；纯采样点定位换算，非渲染投影公式复刻。quad 边长 1 只占
    画面中央 ~1/3，采样必须先投影定位象限中心（±0.25, ±0.25）。
    """
    tan_half = math.tan(math.radians(26.0))
    z = 2.0
    sx = x / (z * tan_half * 1.5)
    sy = -y / (z * tan_half)
    return (sx + 1.0) / 2.0 * width, (sy + 1.0) / 2.0 * height


def _assert_quadrants(image: np.ndarray, label: str) -> None:
    """出图四象限采样与 fixture 方向一致（spec 指定角色；镜像/倒置任一即红）。"""
    height, width = image.shape[:2]
    quadrants = {
        "左上红": _quad_point_pixel(-0.25, 0.25, width, height),
        "右上绿": _quad_point_pixel(0.25, 0.25, width, height),
        "左下蓝": _quad_point_pixel(-0.25, -0.25, width, height),
        "右下黄": _quad_point_pixel(0.25, -0.25, width, height),
    }
    margin = 30.0
    for name, (px, py) in quadrants.items():
        red, green, blue = _median_bgr(image, px, py)
        if name == "左上红":
            assert red > green + margin and red > blue + margin, (
                f"[{label}] {name} 采样({px:.0f},{py:.0f}) RGB=({red:.0f},{green:.0f},{blue:.0f})"
            )
        elif name == "右上绿":
            assert green > red + margin and green > blue + margin, (
                f"[{label}] {name} 采样({px:.0f},{py:.0f}) RGB=({red:.0f},{green:.0f},{blue:.0f})"
            )
        elif name == "左下蓝":
            assert blue > red + margin and blue > green + margin, (
                f"[{label}] {name} 采样({px:.0f},{py:.0f}) RGB=({red:.0f},{green:.0f},{blue:.0f})"
            )
        else:
            assert red > blue + margin and green > blue + margin, (
                f"[{label}] {name} 采样({px:.0f},{py:.0f}) RGB=({red:.0f},{green:.0f},{blue:.0f})"
            )


def test_texture_quadrant_orientation_all_profiles():
    """不对称纹理四角方向（spec 角色）× 四档正交：texture API 与所有 profile 无关。"""
    for profile in PROFILES:
        renderer = _texture_renderer(profile.name)
        try:
            rgb8, width, height = _asymmetric_rgb8()
            renderer.update_textures((TextureDesc("card/1", width, height, rgb8, _fingerprint(rgb8)),))
            result = renderer.render_frame(_frame("card"))
            _assert_quadrants(result.image, profile.name)
        finally:
            renderer.close()


def test_texture_update_timings_and_incremental():
    """换图帧 texture_upload 出现且无 ias_update；同图下一帧两键皆无（零传输）。"""
    renderer = _texture_renderer()
    try:
        rgb8, width, height = _asymmetric_rgb8()
        renderer.update_textures((TextureDesc("card/1", width, height, rgb8, _fingerprint(rgb8)),))
        # 基线帧：首次渲染必然构建 IAS（实例表从空到有）——纹理更新不叠加额外 IAS
        baseline = renderer.render_frame(_frame("card"))
        assert "texture_upload" in baseline.timings_ms, "发生纹理更新的帧必须有 texture_upload 分段"

        # 稳态同图（同指纹）再渲染：门面零下发 → 无 texture_upload；实例未变 → 无 ias_update
        same = renderer.render_frame(_frame("card"))
        assert "texture_upload" not in same.timings_ms
        assert "ias_update" not in same.timings_ms

        # 稳态换图（实例未变）：texture_upload 再现且不触发 IAS 重建（spec：换纹理帧无 ias_update）
        purple = bytes([255, 0, 255] * (width * height))
        renderer.update_textures((TextureDesc("card/1", width, height, purple, _fingerprint(purple)),))
        changed = renderer.render_frame(_frame("card"))
        assert "texture_upload" in changed.timings_ms
        assert "ias_update" not in changed.timings_ms, "纹理热更新不得触发 IAS 重建"
        height_out, width_out = changed.image.shape[:2]
        red, green, blue = _median_bgr(changed.image, width_out / 2, height_out / 2)
        assert red > 100.0 and blue > 100.0 and green < red - 30.0 and green < blue - 30.0, (
            f"换图后中心采样 RGB=({red:.0f},{green:.0f},{blue:.0f}) 非紫（新内容未生效）"
        )
        # 换图后下一帧：无 texture_upload
        settled = renderer.render_frame(_frame("card"))
        assert "texture_upload" not in settled.timings_ms
    finally:
        renderer.close()


def test_render_before_texture_upload_fails():
    renderer = _texture_renderer()
    try:
        with pytest.raises(RuntimeError, match="尚未上传像素"):
            renderer.render_frame(_frame("card"))
    finally:
        renderer.close()


def test_update_textures_requires_prepare_and_alive():
    renderer = NativeRenderer("performance")
    try:
        with pytest.raises(RuntimeError, match="先 prepare"):
            renderer.update_textures(())
    finally:
        renderer.close()
    with pytest.raises(RuntimeError, match="已 close"):
        renderer.update_textures(())


def test_update_textures_rejects_undeclared_id():
    renderer = _texture_renderer()
    try:
        rgb8, width, height = _asymmetric_rgb8()
        with pytest.raises(ValueError, match="未在静态场景材质目录内声明"):
            renderer.update_textures((TextureDesc("ghost", width, height, rgb8, _fingerprint(rgb8)),))
    finally:
        renderer.close()


def test_texture_material_on_uvless_mesh_rejected():
    """纹理材质落在无 UV 网格（评审 M1）：实例级显式拒绝——closest-hit 在
    has_texture 时无条件解引用 texcoords，无 UV 组合不静默无纹理也不 UB。"""
    scene = StaticSceneDesc(
        meshes=(MeshDesc("quad", _QUAD, texcoords=_QUAD_UV), MeshDesc("cube", _TRIANGLE_SOUP)),
        materials=(MaterialDesc("card", (1.0, 1.0, 1.0), texture_id="card/1"),),
    )
    renderer = NativeRenderer("performance")
    try:
        renderer.prepare(scene)
        rgb8, width, height = _asymmetric_rgb8()
        renderer.update_textures((TextureDesc("card/1", width, height, rgb8, _fingerprint(rgb8)),))
        with pytest.raises(ValueError, match="无 UV 网格"):
            renderer.render_frame(
                FrameDesc(
                    instances=(InstanceDesc("cube", "card", _IDENTITY12),),
                    camera=_camera(),
                    key_light=_frame().key_light,
                    wrist_position=_frame().wrist_position,
                    wrist_emission=_frame().wrist_emission,
                    wrist_on=True,
                    environment_bottom=_frame().environment_bottom,
                    environment_top=_frame().environment_top,
                )
            )
    finally:
        renderer.close()
