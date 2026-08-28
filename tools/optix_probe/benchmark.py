"""#926 OptiX 默认档裁决测量 harness（双闸对拍的性能闸 + 裁决表）。

生产 `RenderSnapshot` fixture（与 tests/simulator/render/contract.py 契约摆位
同款：默认布局 + 六方块条带正上方悬停 + 默认光照/材质）驱动真实
`OptixRenderer`——测的就是生产链路（Python `SceneRenderer.render()` 入口：
快照→desc 纯值转换 + native 路径追踪/NIS → BGR host buffer），不再复刻 P0
场景（PR-B 集成前测量已完成历史使命，results/ 与 results_production/ 证据
原样保留）。

测量编排（每档）：

- 首次启动：`OptixRenderer` 构造（native 上下文）；
- prepare：静态场景 + 预热帧（ADR 0025 决策 3，红线外，冷启动不混入）；
- 预热 3 帧 + 正式 30 帧（帧间微移法兰 ±1mm 触发逐帧实例/IAS 更新，对拍真实
  CAPTURE 节奏——每次拍照位姿不同）：Python render() 入口 mean/P95，
  红线 200ms（#926；JPEG/TCP 另计不纳入）；
- IAS update 分段：native `render_frame` 的 timings_ms 经 params 纯值转换直驱
  native facade（分段专用；入口测量仍走 OptixRenderer）；
- 业务闸：`_color_gate`（生产 ColorDetector 六色，#926）。

输出：results.json + results.md（默认档裁决表：候选 performance/balanced/
quality，reference 只记录永不默认；**三闸齐过才可切 auto 缺省**——自动契约闸
由 pytest `optix_gpu` 组锁定、红线与本表、人工拟真闸回写 issue #926）。

运行（仓库根，需已 `uv sync --extra optix ...`）：

    uv run --extra optix python tools/optix_probe/benchmark.py
"""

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
from simulator_optix import PROFILES, NativeRenderer, RenderProfile, probe_runtime

from embodied_agent.vision.opencv.detector import ColorDetector
from robot_protocol.pose import RobotPose
from simulator.config.mount import DEFAULT_LIGHTING, DEFAULT_LIGHTING_ACTIVE, DEFAULT_MATERIALS
from simulator.render.camera import VirtualCamera
from simulator.render.materials import load_material_catalog
from simulator.render.optix.params import (
    frame_desc_from_snapshot,
    static_scene_desc_from_snapshot,
    texture_descs_from_snapshot,
)
from simulator.render.optix.renderer import OptixRenderer
from simulator.render.state import RenderState
from simulator.world.entities import CAMERA_DX_DEFAULT
from simulator.world.layout import default_world
from simulator.world.spring import FLANGE_DOWN_QUATERNION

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

# 契约摆位常量：与 tests/simulator/render/contract.py 同款镜像（tools 不 import
# tests/，两处以注释互指；漂移由 test_optix_gpu 的投影/检出落点断言暴露）
_RIG_LOCAL_X = -0.15
_RIG_LOCAL_Y = 0.0
_RIG_FLANGE_Z = 0.40
# 帧间微移量（米）：逐帧实例变换不同，触发 IAS 更新（对拍真实 CAPTURE 节奏）
_FRAME_JITTER_M = 0.001
_RED_LINE_MS = 200.0
# IAS 分段诊断帧数（native timings_ms 直采）
_IAS_FRAMES = 10


def _display_driver_version() -> str:
    try:
        return subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
            text=True,
            timeout=5,
        ).splitlines()[0]
    except (FileNotFoundError, subprocess.SubprocessError, IndexError):
        return "无法读取"


def _make_rig() -> tuple[object, RenderState, VirtualCamera]:
    """生产契约摆位（contract.py 同款镜像）：默认世界悬停六方块条带正上方 +
    默认渲染状态（default 光照 / 默认材质 / 零畸变）。"""
    world = default_world(seed=42)
    center_x, center_y = world.table_to_base(_RIG_LOCAL_X, _RIG_LOCAL_Y)
    world.move_flange(
        RobotPose(
            x=center_x - CAMERA_DX_DEFAULT,
            y=center_y,
            z=_RIG_FLANGE_Z,
            qw=FLANGE_DOWN_QUATERNION[0],
            qx=FLANGE_DOWN_QUATERNION[1],
            qy=FLANGE_DOWN_QUATERNION[2],
            qz=FLANGE_DOWN_QUATERNION[3],
        )
    )
    state = RenderState(
        lighting=DEFAULT_LIGHTING,
        materials=load_material_catalog(),
        active_lighting=DEFAULT_LIGHTING_ACTIVE,
        active_materials=dict(DEFAULT_MATERIALS),
        distortion=(0.0, 0.0, 0.0, 0.0, 0.0),
    )
    return world, state, VirtualCamera()


def _jitter_pose(world, step: int) -> RobotPose:
    """法兰微移 ±1mm：每帧实例变换不同，触发逐帧 IAS 更新。"""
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


def _ias_segment(profile: RenderProfile, world, state: RenderState, camera: VirtualCamera) -> dict:
    """IAS update 分段：native facade 直驱（params 纯值转换，公开函数），采集
    timings_ms（含 ias_update）——入口测量仍走 OptixRenderer，此段只做细化归因。"""
    native = NativeRenderer(profile.name)
    try:
        snapshot = state.snapshot(world, camera)
        native.prepare(static_scene_desc_from_snapshot(snapshot))
        native.update_textures(
            texture_descs_from_snapshot(snapshot)
        )  # 评审 M2：场景含 card/<slot> 纹理材质，缺同步会被门面拒绝
        timings: list[dict[str, float]] = []
        for step in range(_IAS_FRAMES):
            world.move_flange(_jitter_pose(world, step))
            frame = state.snapshot(world, camera)
            native.update_textures(texture_descs_from_snapshot(frame))  # 与生产 adapter 同节奏（指纹不变零传输）
            timings.append(native.render_frame(frame_desc_from_snapshot(frame)).timings_ms)
        return _mean_timings(timings)
    finally:
        native.close()


def _run_profile(profile: RenderProfile, output: Path, warmup: int, frames: int) -> dict:
    world, state, camera = _make_rig()

    cold_wall_start = time.perf_counter()
    renderer = OptixRenderer(profile.name)
    cold_wall_ms = (time.perf_counter() - cold_wall_start) * 1000.0
    try:
        prepare_start = time.perf_counter()
        renderer.prepare(state.snapshot(world, camera))
        prepare_ms = (time.perf_counter() - prepare_start) * 1000.0

        for index in range(warmup):
            world.move_flange(_jitter_pose(world, index))
            renderer.render(state.snapshot(world, camera))

        wall_times: list[float] = []
        first_business_ms = 0.0
        image: np.ndarray | None = None
        for index in range(frames):
            world.move_flange(_jitter_pose(world, warmup + index))
            snapshot = state.snapshot(world, camera)  # 快照组装在计时外（红线 = render() 入口）
            started = time.perf_counter()
            image = renderer.render(snapshot)
            wall_ms = (time.perf_counter() - started) * 1000.0
            if index == 0:
                first_business_ms = wall_ms
            wall_times.append(wall_ms)

        if image is None:
            raise RuntimeError("正式测量帧数必须大于 0")
        image_path = output / f"{profile.name}.png"
        if not cv2.imwrite(str(image_path), image):
            raise RuntimeError(f"PNG 保存失败：{image_path}")

        distribution = _distribution(wall_times)
        color_gate = _color_gate(image)
        red_line_passed = distribution["mean"] <= _RED_LINE_MS and distribution["p95"] <= _RED_LINE_MS
        # reference 档只记录不作通过判据（#924 验收口径；#926：永不作为 auto 默认）
        gating = profile.name != "reference"
        return {
            "profile": profile.name,
            "input": {"width": profile.width, "height": profile.height, "samples": profile.samples},
            "output": {"width": profile.output_width, "height": profile.output_height, "nis": profile.uses_nis},
            "display_driver": _display_driver_version(),
            "build_toolchain": BUILD_TOOLCHAIN,
            "red_line_ms": _RED_LINE_MS,
            "cold_start": {"constructor_wall_ms": cold_wall_ms},
            "prepare_ms": prepare_ms,
            "first_business_frame_ms": first_business_ms,
            "steady_wall_ms": distribution,
            "ias_update_gpu_ms": _ias_segment(profile, world, state, camera).get("ias_update"),
            "correctness": {
                "shape": list(image.shape),
                "min": int(image.min()),
                "max": int(image.max()),
                "color_gate": color_gate,
                "image": str(image_path),
            },
            "gating": gating,
            "passed": gating and red_line_passed and bool(color_gate["passed"]),
            "red_line_passed": red_line_passed,
        }
    finally:
        renderer.close()


def _write_markdown(results: list[dict], path: Path) -> None:
    first = results[0]
    gpu = probe_runtime().get("gpu", "未知")
    lines = [
        "# OptiX 默认档裁决测量（PR-D / #926）",
        "",
        f"- 系统：{platform.platform()}；Python：{platform.python_version()}",
        f"- GPU/驱动：{gpu}（{first['build_toolchain']['cuda_architecture']}，驱动 {first['display_driver']}）",
        "- 认证工具链：scikit-build-core 1.0.3 -> CMake 4.1.0-rc4（Ninja 1.12.1）-> "
        "MSVC 19.50.35730 + nvcc 12.9.86，OptiX SDK 9.1.0，NIS v1.0.3",
        "- 测量入口：Python `SceneRenderer.render()`（快照→desc 转换 + native 路径追踪/NIS → BGR host buffer）；",
        "  JPEG/TCP 不计；快照组装在计时外；帧间微移 ±1mm 触发逐帧 IAS 更新（对拍真实 CAPTURE 节奏）",
        f"- 红线：预热后 30 帧 mean/P95 ≤ {_RED_LINE_MS:.0f}ms；六色生产 ColorDetector 全命中",
        "",
        "## 默认档裁决表（候选 = performance/balanced/quality；reference 只记录永不默认）",
        "",
        "| 档位 | 平均 ms | P50 ms | P95 ms | 最小 ms | 最大 ms | 六色 | 红线 | 候选资格 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for result in results:
        steady = result["steady_wall_ms"]
        colors = result["correctness"]["color_gate"]
        if not result["gating"]:
            verdict = "只记录（永不默认）"
        elif result["passed"]:
            verdict = "通过（候选）"
        else:
            verdict = "淘汰"
        lines.append(
            f"| {result['profile']} | {steady['mean']:.1f} | {steady['p50']:.1f} | {steady['p95']:.1f} | "
            f"{steady['min']:.1f} | {steady['max']:.1f} | "
            f"{'通过' if colors['passed'] else '失败'} | {'通过' if result['red_line_passed'] else '失败'} | {verdict} |"
        )
    lines.extend(
        [
            "",
            "> 三闸裁决（#926）：候选须同时过 **自动业务契约**（pytest `optix_gpu` 组，",
            "> tests/simulator/render/optix/test_optix_gpu.py）、**红线**（本表）与**人工拟真**",
            "> （与真机反伽马参照图并排，#743 纯人工裁决，结果回写 issue #926）。三闸齐过才把",
            "> 缺省 backend 切 `auto`；多档通过时优先人工观感最佳且 P95 留余量者，不只选最快档。",
            "",
            "## 分段记录（红线外）",
            "",
        ]
    )
    for result in results:
        segments = [
            f"首次启动（构造）{result['cold_start']['constructor_wall_ms']:.0f}ms",
            f"prepare {result['prepare_ms']:.0f}ms",
            f"首个业务帧 {result['first_business_frame_ms']:.1f}ms",
        ]
        if result["ias_update_gpu_ms"] is not None:
            segments.append(f"IAS 更新 GPU 均值 {result['ias_update_gpu_ms']:.3f}ms")
        lines.append(f"- `{result['profile']}`：{'；'.join(segments)}")
    lines.extend(["", "## 六色检测计数", ""])
    for result in results:
        counts = result["correctness"]["color_gate"]["counts"]
        lines.append(f"- `{result['profile']}`：{counts}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(profiles: Iterable[RenderProfile], output: Path, warmup: int, frames: int) -> list[dict]:
    output.mkdir(parents=True, exist_ok=True)
    results = [_run_profile(profile, output, warmup, frames) for profile in profiles]
    (output / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(results, output / "results.md")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="#926 OptiX 默认档裁决测量（四档全矩阵）")
    parser.add_argument("--profile", choices=[profile.name for profile in PROFILES], action="append")
    parser.add_argument("--output", type=Path, default=Path("tools/optix_probe/results_pr_d"))
    parser.add_argument("--warmup", type=int, default=3)
    parser.add_argument("--frames", type=int, default=30)
    args = parser.parse_args()
    selected = tuple(profile for profile in PROFILES if not args.profile or profile.name in args.profile)
    results = run(selected, args.output, args.warmup, args.frames)
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
