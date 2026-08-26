"""#914 正式测量 harness。"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import time
from collections.abc import Iterable
from pathlib import Path

import cv2
import numpy as np

from embodied_agent.vision.opencv.detector import ColorDetector
from optix_probe import OptixProbeRenderer
from optix_probe.profiles import PROFILES, RenderProfile

BUILD_TOOLCHAIN = {
    "scikit_build_core": "1.0.3",
    "cmake": "4.1.0-rc4",
    "generator": "Ninja 1.12.1",
    "msvc": "19.50.35730 (Visual Studio 2026)",
    "cuda_compiler": "12.9.86",
    "cuda_architecture": "sm_120",
    "optix_sdk": "9.1.0",
    "pybind11": "3.1.0",
}


def _display_driver_version() -> str:
    try:
        return subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True,
            timeout=5,
        ).splitlines()[0]
    except (FileNotFoundError, subprocess.SubprocessError, IndexError):
        return "无法读取"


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


def _color_gate(rgb: np.ndarray) -> dict[str, object]:
    detector = ColorDetector()
    colors = detector.colors()
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    detections = detector.detect_all(bgr, colors)
    counts = {color: len(detections[color]) for color in colors}
    return {
        "passed": all(counts[color] >= 1 for color in colors),
        "counts": counts,
    }


def _run_profile(profile: RenderProfile, output: Path, warmup: int, frames: int, diagnostic_frames: int) -> dict:
    cold_wall_start = time.perf_counter()
    renderer = OptixProbeRenderer(
        profile.width, profile.height, profile.output_width, profile.output_height, profile.samples
    )
    cold_wall_ms = (time.perf_counter() - cold_wall_start) * 1000.0

    warmup_wall_times: list[float] = []
    warmup_gpu_timings: list[dict[str, float]] = []
    for index in range(warmup):
        started = time.perf_counter()
        _, timings = renderer.render_frame(camera_phase=index * 0.02)
        warmup_wall_times.append((time.perf_counter() - started) * 1000.0)
        warmup_gpu_timings.append(timings)

    wall_times: list[float] = []
    gpu_timings: list[dict[str, float]] = []
    first_business_ms = 0.0
    pixels: np.ndarray | None = None
    for index in range(frames):
        started = time.perf_counter()
        pixels, timings = renderer.render_frame(camera_phase=(warmup + index) * 0.02)
        wall_ms = (time.perf_counter() - started) * 1000.0
        if index == 0:
            first_business_ms = wall_ms
        wall_times.append(wall_ms)
        gpu_timings.append(timings)

    diagnostic_wall: list[float] = []
    diagnostic_gpu: list[dict[str, float]] = []
    for index in range(diagnostic_frames):
        started = time.perf_counter()
        _, timings = renderer.render_frame(camera_phase=(warmup + frames + index) * 0.02, move_instance=True)
        diagnostic_wall.append((time.perf_counter() - started) * 1000.0)
        diagnostic_gpu.append(timings)

    if pixels is None:
        raise RuntimeError("正式测量帧数必须大于 0")
    image_path = output / f"{profile.name}.png"
    if not cv2.imwrite(str(image_path), cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR)):
        raise RuntimeError(f"PNG 保存失败：{image_path}")
    color_gate = _color_gate(pixels)
    shape_ok = pixels.shape == (profile.output_height, profile.output_width, 3)
    value_ok = pixels.dtype == np.uint8 and pixels.size > 0
    distribution = _distribution(wall_times)
    passed = (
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
            "shape": list(pixels.shape),
            "shape_ok": shape_ok,
            "value_ok": value_ok,
            "min": int(pixels.min()),
            "max": int(pixels.max()),
            "color_gate": color_gate,
            "image": str(image_path),
        },
        "passed": passed,
    }


def _write_markdown(results: list[dict], path: Path) -> None:
    lines = [
        "# OptiX P0 实测结果",
        "",
        f"- 系统：{platform.platform()}",
        f"- Python：{platform.python_version()}",
        "- 构建链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> MSVC 19.50.35730 + nvcc 12.9.86",
        f"- GPU/驱动：RTX 5060 Laptop，驱动 {results[0]['display_driver']}，sm_120",
        "- SDK：OptiX 9.1.0，NVIDIA Image Scaling v1.0.3",
        "- VS 2026 超出 CUDA 12.9 声明支持范围，构建显式使用 nvcc `-allow-unsupported-compiler`",
        "- 正式门槛：平均值 <=200ms、P95 <=200ms、六色检测通过",
        "",
        "| 档位 | 平均值 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 结论 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for result in results:
        steady = result["steady_wall_ms"]
        colors = result["correctness"]["color_gate"]
        lines.append(
            f"| {result['profile']} | {steady['mean']:.3f} | {steady['p50']:.3f} | {steady['p95']:.3f} | "
            f"{steady['min']:.3f} | {steady['max']:.3f} | {'通过' if colors['passed'] else '失败'} | "
            f"{'通过' if result['passed'] else '失败'} |"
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
        lines.append(
            f"- `{result['profile']}`：冷启动 {cold['python_wall_ms']:.3f}ms；"
            f"首次 launch/预热 {warmup['first_launch_wall_ms']:.3f}ms；"
            f"IAS 更新均值 {ias['gpu_mean_ms']['ias_update']:.3f}ms；诊断组端到端均值 {ias['wall_ms']['mean']:.3f}ms"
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
    parser = argparse.ArgumentParser(description="#914 OptiX P0 正式测量")
    parser.add_argument("--profile", choices=[profile.name for profile in PROFILES], action="append")
    parser.add_argument("--output", type=Path, default=Path("tools/optix_probe/results"))
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--frames", type=int, default=30)
    parser.add_argument("--diagnostic-frames", type=int, default=30)
    args = parser.parse_args()
    selected = tuple(profile for profile in PROFILES if not args.profile or profile.name in args.profile)
    results = run(selected, args.output, args.warmup, args.frames, args.diagnostic_frames)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
