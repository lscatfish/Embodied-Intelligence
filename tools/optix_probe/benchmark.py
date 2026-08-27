"""#914/#924 OptiX 生产 wheel 正式测量 harness。

native/CUDA/NIS 实现已迁入生产 sidecar wheel `native/simulator_optix`
（distribution `embodied-simulator-optix`，import `simulator_optix`）；本脚本只保留
测量编排与 P0 基准场景（#914 的 12 实例场景在 Python 侧复刻，视觉口径不变）。
固定链路：路径追踪 -> OptiXDenoiser -> Neutral tone mapping -> NIS/直出 BGR。

运行（仓库根，vsdev 提供构建/运行链；需已 `uv sync --extra optix ...`）：

    vsdev uv run --extra optix python tools/optix_probe/benchmark.py

输出目录缺省 `results_production/`（P0 证据 `results/` 原样保留，不覆盖）。
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import statistics
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path

import cv2
import numpy as np
from simulator_optix import PROFILES, NativeRenderer, RenderProfile
from simulator_optix.desc import (
    AreaLightDesc,
    CameraDesc,
    FrameDesc,
    InstanceDesc,
    MaterialDesc,
    MeshDesc,
    StaticSceneDesc,
)

from embodied_agent.vision.opencv.detector import ColorDetector

BUILD_TOOLCHAIN = {
    "scikit_build_core": "1.0.3",
    "cmake": "4.1.0-rc4",
    "generator": "Ninja 1.12.1",
    "msvc": "19.50.35730 (Visual Studio 2026)",
    "cuda_compiler": "12.9.86",
    "cuda_architecture": "sm_120",
    "optix_sdk": "9.1.0",
    "pybind11": "3.1.0",
    "nis": "NVIDIA Image Scaling v1.0.3",
}

# P0 环境天空（#914 miss 着色器常量，强度 0.65 已折入）
_ENV_BOTTOM = (0.72 * 0.65, 0.76 * 0.65, 0.82 * 0.65)
_ENV_TOP = (0.92 * 0.65, 0.94 * 0.65, 1.00 * 0.65)
_WRIST_EMISSION = (0.018, 0.017, 0.015)

# P0 硬编码 8 色材质表（顺序即材质索引）
_MATERIALS = (
    ("grey", (0.42, 0.44, 0.46)),
    ("dark_grey", (0.34, 0.37, 0.40)),
    ("red", (0.85, 0.025, 0.025)),
    ("orange", (1.0, 0.34, 0.0)),
    ("yellow", (1.0, 0.82, 0.015)),
    ("green", (0.025, 0.72, 0.035)),
    ("blue", (0.025, 0.10, 0.88)),
    ("purple", (0.56, 0.025, 0.72)),
)

# P0 12 实例布局：(mesh, 材质 id, (sx, sy, sz, tx, ty, tz))
_INSTANCE_TABLE = (
    ("plane", "grey", (1.2, 0.9, 1.0, 0.0, 0.0, 0.0)),
    ("cube", "dark_grey", (0.38, 0.28, 0.012, 0.25, 0.15, 0.001)),
    ("cube", "dark_grey", (0.40, 0.012, 0.035, 0.25, 0.285, 0.013)),
    ("cube", "dark_grey", (0.40, 0.012, 0.035, 0.25, 0.015, 0.013)),
    ("cube", "dark_grey", (0.012, 0.28, 0.035, 0.055, 0.15, 0.013)),
    ("cube", "red", (0.055, 0.055, 0.055, -0.28, -0.16, 0.001)),
    ("cube", "orange", (0.055, 0.055, 0.055, -0.10, -0.16, 0.001)),
    ("cube", "yellow", (0.055, 0.055, 0.055, 0.08, -0.16, 0.001)),
    ("cube", "dark_grey", (0.055, 0.055, 0.055, -0.28, 0.02, 0.001)),
    ("cube", "blue", (0.055, 0.055, 0.055, -0.10, 0.02, 0.001)),
    ("cube", "purple", (0.055, 0.055, 0.055, 0.08, 0.02, 0.001)),
    ("plane", "green", (0.055, 0.055, 1.0, -0.28, 0.02, 0.0561)),
)
_MOVED_INSTANCE = 5  # P0 诊断组移动的实例（红块）


def _display_driver_version() -> str:
    try:
        return subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True,
            timeout=5,
        ).splitlines()[0]
    except (FileNotFoundError, subprocess.SubprocessError, IndexError):
        return "无法读取"


def _unit_cube() -> tuple[tuple[float, float, float], ...]:
    """P0 make_unit_cube：x/y ∈ [-0.5, 0.5]，z ∈ [0, 1]，12 三角形面汤。"""
    corners = {
        "p000": (-0.5, -0.5, 0.0),
        "p100": (0.5, -0.5, 0.0),
        "p110": (0.5, 0.5, 0.0),
        "p010": (-0.5, 0.5, 0.0),
        "p001": (-0.5, -0.5, 1.0),
        "p101": (0.5, -0.5, 1.0),
        "p111": (0.5, 0.5, 1.0),
        "p011": (-0.5, 0.5, 1.0),
    }
    faces = (
        ("p000", "p110", "p100"),
        ("p000", "p010", "p110"),
        ("p001", "p101", "p111"),
        ("p001", "p111", "p011"),
        ("p000", "p100", "p101"),
        ("p000", "p101", "p001"),
        ("p010", "p011", "p111"),
        ("p010", "p111", "p110"),
        ("p000", "p001", "p011"),
        ("p000", "p011", "p010"),
        ("p100", "p110", "p111"),
        ("p100", "p111", "p101"),
    )
    return tuple(corners[corner] for face in faces for corner in face)


def _unit_plane(subdivisions: int = 40) -> tuple[tuple[float, float, float], ...]:
    """P0 make_unit_plane：subdivisions² 网格，z=0，双三角形/格。"""
    vertices: list[tuple[float, float, float]] = []
    for row in range(subdivisions):
        for column in range(subdivisions):
            x0 = -0.5 + column / subdivisions
            x1 = -0.5 + (column + 1) / subdivisions
            y0 = -0.5 + row / subdivisions
            y1 = -0.5 + (row + 1) / subdivisions
            vertices.extend(
                (
                    (x0, y0, 0.0),
                    (x1, y0, 0.0),
                    (x1, y1, 0.0),
                    (x0, y0, 0.0),
                    (x1, y1, 0.0),
                    (x0, y1, 0.0),
                )
            )
    return tuple(vertices)


def _static_scene() -> StaticSceneDesc:
    return StaticSceneDesc(
        meshes=(MeshDesc("cube", _unit_cube()), MeshDesc("plane", _unit_plane())),
        materials=tuple(MaterialDesc(name, diffuse) for name, diffuse in _MATERIALS),
    )


def _transform(sx: float, sy: float, sz: float, tx: float, ty: float, tz: float) -> tuple[float, ...]:
    return (sx, 0.0, 0.0, tx, 0.0, sy, 0.0, ty, 0.0, 0.0, sz, tz)


def _instances(move_x: float | None = None) -> tuple[InstanceDesc, ...]:
    table = list(_INSTANCE_TABLE)
    if move_x is not None:
        mesh, material, (sx, sy, sz, tx, ty, tz) = table[_MOVED_INSTANCE]
        table[_MOVED_INSTANCE] = (mesh, material, (sx, sy, sz, tx + move_x, ty, tz))
    return tuple(InstanceDesc(mesh, material, _transform(*values)) for mesh, material, values in table)


def _camera(phase: float, aspect: float) -> CameraDesc:
    """P0 update_camera：绕 z 轴微幅环绕俯视（52° 垂直视场，v 轴取负朝下）。"""

    def sub(a, b):
        return (a[0] - b[0], a[1] - b[1], a[2] - b[2])

    def add(a, b):
        return (a[0] + b[0], a[1] + b[1], a[2] + b[2])

    def mul(a, f):
        return (a[0] * f, a[1] * f, a[2] * f)

    def cross(a, b):
        return (
            a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0],
        )

    def norm(a):
        return mul(a, 1.0 / math.sqrt(max(sum(c * c for c in a), 1.0e-20)))

    eye = (0.02 * math.sin(phase), 0.02 * math.cos(phase), 1.0)
    target = (0.0, 0.0, 0.02)
    forward = norm(sub(target, eye))
    right = norm(cross(forward, (0.0, 1.0, 0.0)))
    up = cross(right, forward)
    tan_half = math.tan(52.0 * math.pi / 360.0)
    return CameraDesc(
        eye=eye,
        u=mul(right, tan_half * aspect),
        v=mul(up, -tan_half),
        w=forward,
    )


def _frame_desc(profile: RenderProfile, phase: float, move_x: float | None = None) -> FrameDesc:
    aspect = profile.width / profile.height
    eye = (0.02 * math.sin(phase), 0.02 * math.cos(phase), 1.0)
    return FrameDesc(
        instances=_instances(move_x),
        camera=_camera(phase, aspect),
        key_light=AreaLightDesc(
            corner=(-0.25, -0.10, 0.62),
            edge_u=(0.50, 0.0, 0.0),
            edge_v=(0.0, 0.50, 0.0),
            normal=(0.0, 0.0, -1.0),
            emission=(6.5, 6.5, 6.5),
        ),
        wrist_position=(eye[0] + 0.03, eye[1] + 0.02, eye[2] - 0.04),
        wrist_emission=_WRIST_EMISSION,
        wrist_on=True,
        environment_bottom=_ENV_BOTTOM,
        environment_top=_ENV_TOP,
    )


def _distribution(values: list[float]) -> dict[str, float]:
    samples = np.asarray(values, dtype=np.float64)
    return {
        "mean": float(samples.mean()),
        "p50": float(np.percentile(samples, 50)),
        "p95": float(np.percentile(samples, 95)),
        "min": float(samples.min()),
        "max": float(samples.max()),
    }


def _mean_timings(frames: list[dict[str, float]]) -> dict[str, float]:
    keys = sorted({key for frame in frames for key in frame})
    return {key: statistics.fmean(frame[key] for frame in frames if key in frame) for key in keys}


def _color_gate(bgr: np.ndarray) -> dict[str, object]:
    detector = ColorDetector()
    colors = detector.colors()
    detections = detector.detect_all(bgr, colors)
    counts = {color: len(detections[color]) for color in colors}
    return {
        "passed": all(counts[color] >= 1 for color in colors),
        "counts": counts,
    }


def _run_profile(profile: RenderProfile, output: Path, warmup: int, frames: int, diagnostic_frames: int) -> dict:
    cold_wall_start = time.perf_counter()
    renderer = NativeRenderer(profile.name)
    renderer.prepare(_static_scene())
    cold_wall_ms = (time.perf_counter() - cold_wall_start) * 1000.0

    warmup_wall_times: list[float] = []
    warmup_gpu_timings: list[dict[str, float]] = []
    for index in range(warmup):
        started = time.perf_counter()
        result = renderer.render_frame(_frame_desc(profile, index * 0.02))
        warmup_wall_times.append((time.perf_counter() - started) * 1000.0)
        warmup_gpu_timings.append(result.timings_ms)

    wall_times: list[float] = []
    gpu_timings: list[dict[str, float]] = []
    first_business_ms = 0.0
    image: np.ndarray | None = None
    for index in range(frames):
        started = time.perf_counter()
        result = renderer.render_frame(_frame_desc(profile, (warmup + index) * 0.02))
        wall_ms = (time.perf_counter() - started) * 1000.0
        if index == 0:
            first_business_ms = wall_ms
        wall_times.append(wall_ms)
        gpu_timings.append(result.timings_ms)
        image = result.image

    diagnostic_wall: list[float] = []
    diagnostic_gpu: list[dict[str, float]] = []
    for index in range(diagnostic_frames):
        phase = (warmup + frames + index) * 0.02
        started = time.perf_counter()
        # P0 诊断组：移动红块（实例 5）触发 IAS UPDATE
        result = renderer.render_frame(_frame_desc(profile, phase, move_x=0.015 * math.sin(phase)))
        diagnostic_wall.append((time.perf_counter() - started) * 1000.0)
        diagnostic_gpu.append(result.timings_ms)

    if image is None:
        raise RuntimeError("正式测量帧数必须大于 0")
    image_path = output / f"{profile.name}.png"
    if not cv2.imwrite(str(image_path), image):
        raise RuntimeError(f"PNG 保存失败：{image_path}")
    color_gate = _color_gate(image)
    shape_ok = image.shape == (profile.output_height, profile.output_width, 3)
    value_ok = image.dtype == np.uint8 and image.size > 0
    distribution = _distribution(wall_times)
    # reference 档只记录不作通过判据（#924 验收口径）
    gating = profile.name != "reference"
    passed = gating and (
        distribution["mean"] <= 200.0
        and distribution["p95"] <= 200.0
        and shape_ok
        and value_ok
        and bool(color_gate["passed"])
    )
    return {
        "profile": profile.name,
        "input": {"width": profile.width, "height": profile.height, "samples": profile.samples},
        "output": {"width": profile.output_width, "height": profile.output_height, "nis": profile.uses_nis},
        "environment": renderer.environment(),
        "display_driver": _display_driver_version(),
        "build_toolchain": BUILD_TOOLCHAIN,
        "cold_start": {"python_wall_ms": cold_wall_ms, "native_ms": renderer.cold_start_timings()},
        "warmup": {
            "first_launch_wall_ms": warmup_wall_times[0],
            "wall_ms": _distribution(warmup_wall_times),
            "gpu_mean_ms": _mean_timings(warmup_gpu_timings),
        },
        "first_business_frame_ms": first_business_ms,
        "steady_wall_ms": distribution,
        "gpu_mean_ms": _mean_timings(gpu_timings),
        "ias_diagnostic": {
            "wall_ms": _distribution(diagnostic_wall),
            "gpu_mean_ms": _mean_timings(diagnostic_gpu),
        },
        "correctness": {
            "shape": list(image.shape),
            "shape_ok": shape_ok,
            "value_ok": value_ok,
            "min": int(image.min()),
            "max": int(image.max()),
            "color_gate": color_gate,
            "image": str(image_path),
        },
        "gating": gating,
        "passed": passed,
    }


def _write_markdown(results: list[dict], path: Path) -> None:
    lines = [
        "# OptiX 生产 wheel 实测结果（PR-B）",
        "",
        f"- 系统：{platform.platform()}",
        f"- Python：{platform.python_version()}",
        "- 构建链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> MSVC 19.50.35730 + nvcc 12.9.86",
        f"- GPU/驱动：{results[0]['environment']['gpu']}，驱动 {results[0]['display_driver']}，sm_120",
        "- SDK：OptiX 9.1.0，NVIDIA Image Scaling v1.0.3",
        "- VS 2026 超出 CUDA 12.9 声明支持范围，构建显式使用 nvcc `-allow-unsupported-compiler`",
        "- 正式门槛（performance/balanced/quality）：平均值 <=200ms、P95 <=200ms、六色检测通过；reference 只记录",
        "",
        "| 档位 | 平均值 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 结论 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for result in results:
        steady = result["steady_wall_ms"]
        colors = result["correctness"]["color_gate"]
        verdict = "通过" if result["passed"] else ("只记录" if not result["gating"] else "失败")
        lines.append(
            f"| {result['profile']} | {steady['mean']:.3f} | {steady['p50']:.3f} | {steady['p95']:.3f} | "
            f"{steady['min']:.3f} | {steady['max']:.3f} | {'通过' if colors['passed'] else '失败'} | {verdict} |"
        )
    lines.extend(["", "## 分段均值", ""])
    for result in results:
        timings = ", ".join(f"{key}={value:.3f}ms" for key, value in result["gpu_mean_ms"].items())
        lines.append(f"- `{result['profile']}`：{timings}")
    lines.extend(["", "## 冷启动与 IAS 诊断", ""])
    for result in results:
        cold = result["cold_start"]
        warmup = result["warmup"]
        ias = result["ias_diagnostic"]
        ias_update = ias["gpu_mean_ms"].get("ias_update", float("nan"))
        lines.append(
            f"- `{result['profile']}`：冷启动 {cold['python_wall_ms']:.3f}ms；"
            f"首次 launch/预热 {warmup['first_launch_wall_ms']:.3f}ms；"
            f"IAS 更新均值 {ias_update:.3f}ms；诊断组端到端均值 {ias['wall_ms']['mean']:.3f}ms"
        )
    lines.extend(["", "## 六色检测", ""])
    for result in results:
        counts = result["correctness"]["color_gate"]["counts"]
        lines.append(f"- `{result['profile']}`：{counts}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(
    profiles: Iterable[RenderProfile], output: Path, warmup: int, frames: int, diagnostic_frames: int
) -> list[dict]:
    output.mkdir(parents=True, exist_ok=True)
    results = [_run_profile(profile, output, warmup, frames, diagnostic_frames) for profile in profiles]
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(results, output / "results.md")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="#924 OptiX 生产 wheel 正式测量（四档命名档）")
    parser.add_argument("--profile", choices=[profile.name for profile in PROFILES], action="append")
    parser.add_argument("--output", type=Path, default=Path("tools/optix_probe/results_production"))
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--diagnostic-frames", type=int, default=30)
    args = parser.parse_args()
    selected = tuple(profile for profile in PROFILES if not args.profile or profile.name in args.profile)
    results = run(selected, args.output, args.warmup, args.frames, args.diagnostic_frames)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
