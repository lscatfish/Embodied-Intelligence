# SPDX-License-Identifier: Apache-2.0
"""探针 2：pathtrace 45s 的 CPU/GPU 分割 + 并发对照（explore/webgl-cpu-parallel，临时脚本）。

回答用户追问：「pathtrace 编译 24-32s 与渲染 ~21s，CPU 并发能不能处理？」
按三个成本分拆：
- C1 编译段：异步 GLSL 编译（主线程轮询 isCompiling），驱动侧 CPU 编译——GPU 几乎
  空闲。理论上是 CPU 段。测：单实例首帧（含 3 变体编译）墙钟，与「无渲染纯编译」
  对照（用 min 分辨率帧触发编译后不复用）。
- C2 帧成本：预热后单帧 = setScene 重建（BVH+贴图图集重打包，CPU 上传）+ 4 采样
  GPU + 降噪。测：预热后各帧中位数。
- C3 并发对照：两 PT 实例——实例 A 处于「编译段」（新实例首帧），实例 B 处于
  「渲染段」（已预热后连续帧），同时跑，观测：
  - A 编译是否被 B 渲染拖慢（GPU 争用把编译段也拖慢 → 编译并非纯 CPU 段）；
  - 墙钟重叠收益（串行 A+B 的总 vs 并发 A+B）——若编译确实 CPU 主导，两项应
    几乎完全重叠，总墙钟 ≈ max(A 段, B 段)。

不修改生产代码；复用 render_testkit 线程版面板。脚本临时性，不入生产。
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests/simulator"))

from render_testkit import start_panel_server_thread, stop_panel_server_thread  # noqa: E402
from simulator.render.camera import VirtualCamera  # noqa: E402
from simulator.render.webgl.renderer import WebGLRenderer  # noqa: E402
from simulator.world.layout import default_world  # noqa: E402

_PT_SAMPLES = 4  # 对齐测试采样


def make_pt_renderer(world, width=3072, height=2048):
    """线程版面板 + pathtrace 渲染器（未预热，首帧即编译段）。"""
    panel_url, server, thread = start_panel_server_thread(world)
    renderer = WebGLRenderer(
        camera=VirtualCamera(width=width, height=height),
        page_url=lambda: panel_url + "/capture.html",
        wrist_light=True,
        engine="pathtrace",
        pt_samples=_PT_SAMPLES,
    )
    return renderer, server, thread


def timed(fn):
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0


def main() -> None:
    world = default_world(seed=42)

    # ---- C1/C2 单实例：首帧（编译段）vs 预热后帧（渲染段） ----
    print("== C1/C2 pathtrace 成本分割（3072×2048，4 采样） ==")
    r, sv, th = make_pt_renderer(world)
    try:
        first = timed(lambda: r.render_jpeg(world))  # 首帧：3 变体编译 + 渲染
        frames = []
        for _ in range(3):
            frames.append(timed(lambda: r.render_jpeg(world)))
        med = float(np.median(frames))
        print(f"  首帧（编译段+首渲染）：{first:.2f}s")
        print(f"  预热后帧（渲染段）：{frames}={[f'{t:.2f}' for t in frames]} median={med:.2f}s")
    finally:
        r.close()
        stop_panel_server_thread(sv, th)

    # ---- C3 双实例并发：编译段 vs 渲染段重叠 ----
    print("== C3 编译段(新实例A) 与渲染段(预热后B) 并发重叠 ==")
    rA, svA, thA = make_pt_renderer(world)
    rB, svB, thB = make_pt_renderer(world)
    try:
        # B 先预热到渲染段
        timed(lambda: rB.render_jpeg(world))
        timed(lambda: rB.render_jpeg(world))

        # 串行基线：A 首帧 + B 一帧
        t_serial = timed(lambda: rA.render_jpeg(world)) + timed(lambda: rB.render_jpeg(world))
        print(f"  串行：A首帧 + B一帧 = {t_serial:.2f}s")

        # 并发：A 首帧与 B 一帧同时
        res = {}
        def run_a():
            res["a"] = timed(lambda: rA.render_jpeg(world))
        def run_b():
            res["b"] = timed(lambda: rB.render_jpeg(world))
        t0 = time.perf_counter()
        ta = threading.Thread(target=run_a)
        tb = threading.Thread(target=run_b)
        ta.start(); tb.start()
        ta.join(); tb.join()
        t_conc = time.perf_counter() - t0
        print(f"  并发：A首帧={res['a']:.2f}s（编译段）B一帧={res['b']:.2f}s（渲染段）")
        print(f"  总墙钟：串行 {t_serial:.2f}s vs 并发 {t_conc:.2f}s → 重叠收益 {t_serial/t_conc:.2f}×")
        print(f"  关键判据：A 编译段在并发下是否被 B 渲染拖慢（对比 A 串行首帧 {res['a']:.2f} vs 单实例首帧 {first:.2f}s）")
    finally:
        rA.close(); stop_panel_server_thread(svA, thA)
        rB.close(); stop_panel_server_thread(svB, thB)


if __name__ == "__main__":
    main()