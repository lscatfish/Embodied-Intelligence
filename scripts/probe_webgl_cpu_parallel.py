# SPDX-License-Identifier: Apache-2.0
"""探针：webgl raster 渲染「CPU 并行」可行性（explore/webgl-cpu-parallel，临时脚本）。

回答两个问题：
- Q1 单帧瓶颈归因：GPU 主导还是 CPU（JS evaluate/fetch/上传）主导？
  手段：分辨率梯度（3072×2048 → 1536×1024 → 768×512）。GPU 主导则减半分辨率墙钟
  大幅缩短；CPU evaluate 主导则墙钟几乎不变（JS 主线程成本与分辨率弱相关）。
- Q2 双实例并发吞吐：GPU 排队（并发单帧 ≈ 串行单帧 ×N，吞吐不增）还是
  CPU 并行（并发单帧 ≈ 串行单帧，吞吐 ≈ N×）？
  手段：两个 WebGLRenderer 共享同线程面板，串行 vs 并发渲染同批帧数对比。

不修改生产代码；复用 render_testkit 线程版面板（#891 已入）。脚本不入生产，
结论落 devlog / issue 评论。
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


def make_renderer(world, width, height):
    panel_url, server, thread = start_panel_server_thread(world)
    renderer = WebGLRenderer(
        camera=VirtualCamera(width=width, height=height),
        page_url=lambda: panel_url + "/capture.html",
        wrist_light=True,
    )
    # 预热：浏览器启动并加载出图页（一次）
    asyncio.run(asyncio.to_thread(renderer.render_jpeg, world))
    return renderer, server, thread


def render_n(renderer, world, n):
    ts = []
    for _ in range(n):
        t0 = time.perf_counter()
        renderer.render_jpeg(world)
        ts.append(time.perf_counter() - t0)
    return ts


def main() -> None:
    world = default_world(seed=42)

    # ---- Q1: 分辨率梯度（GPU 主导度） ----
    print("== Q1 单帧瓶颈归因：分辨率梯度（各 3 帧中位数） ==")
    for w, h in [(3072, 2048), (1536, 1024), (768, 512)]:
        r, sv, th = make_renderer(world, w, h)
        ts = render_n(r, world, 3)
        # 首帧含首版实际渲染（预热后），全取不剔除
        med = float(np.median(ts))
        print(f"  {w}x{h}: frames={[f'{t:.2f}' for t in ts]} median={med:.2f}s")
        r.close()
        stop_panel_server_thread(sv, th)

    # ---- Q2: 双实例并发吞吐 ----
    print("== Q2 双实例并发吞吐（3072×2048） ==")
    r1, sv1, th1 = make_renderer(world, 3072, 2048)
    r2, sv2, th2 = make_renderer(world, 3072, 2048)
    try:
        # 串行基线：两实例各 3 帧顺序渲染
        s1 = render_n(r1, world, 3)
        s2 = render_n(r2, world, 3)
        serial_total = sum(s1) + sum(s2)
        print(f"  串行：r1={[f'{t:.2f}' for t in s1]} r2={[f'{t:.2f}' for t in s2]} 总 {serial_total:.2f}s")

        # 并发：两实例同时各渲染 3 帧（独立线程，同步渲染器内部自带工作线程）
        results: dict[str, list[float]] = {}

        def run_conc(renderer, key):
            results[key] = render_n(renderer, world, 3)

        t0 = time.perf_counter()
        t1 = threading.Thread(target=run_conc, args=(r1, "r1"))
        t2 = threading.Thread(target=run_conc, args=(r2, "r2"))
        t1.start(); t2.start()
        t1.join(); t2.join()
        conc_total = time.perf_counter() - t0
        print(f"  并发：r1={[f'{t:.2f}' for t in results['r1']]} r2={[f'{t:.2f}' for t in results['r2']]} 总 {conc_total:.2f}s")
        print(f"  并发/串行 总吞吐比：{conc_total / serial_total:.2f}")
    finally:
        r1.close(); stop_panel_server_thread(sv1, th1)
        r2.close(); stop_panel_server_thread(sv2, th2)


if __name__ == "__main__":
    main()