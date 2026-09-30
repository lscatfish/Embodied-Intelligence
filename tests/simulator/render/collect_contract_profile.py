# SPDX-License-Identifier: Apache-2.0
"""契约颜色档案维护脚本（#1956，非 pytest 收集文件）。

渲染观感/光照/色表变化致契约六色门或畸变节检出失败时，跑本脚本重采档案
（`uv run python tests/simulator/render/collect_contract_profile.py [all|raster|pathtrace|optix]`，
需浏览器与 GPU）：三渲染引擎各渲一帧契约摆位，对六色块顶面中心区域走生产
`sample_color_region` 采样，经 `ColorProfileStore` 追加入库 `contract_colors/`
（waypoint=contract，每引擎一样本/色，编译为多 matcher 并列）——勿手改档案数值。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

_RENDER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(_RENDER_DIR))
sys.path.insert(0, str(_RENDER_DIR.parent))

from contract import _block_marker_points, make_contract_rig  # noqa: E402
from render_testkit import start_panel_server, start_panel_server_thread  # noqa: E402

WAYPOINT = "contract"
STORE_DIR = _RENDER_DIR / "contract_colors"
RECT_HALF = 100  # 块顶面中心 20mm 内圈采样（避开边缘光照渐变）


def _store():
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore

    return ColorProfileStore(base_dir=STORE_DIR)


def _collect_frame(image, world, engine: str) -> None:
    from embodied_agent.vision.opencv.color_profile import sample_color_region

    for color, _point, (u, v) in _block_marker_points(world):
        rect = (int(u) - RECT_HALF, int(v) - RECT_HALF, RECT_HALF * 2, RECT_HALF * 2)
        sample = sample_color_region(image, rect=rect)
        _store().add_sample(WAYPOINT, color.upper(), sample)
        print(f"[{engine}] {color:7s} ranges={sample.ranges} area={sample.area:.0f} median={sample.median_hsv}")


def _raster() -> None:
    from simulator.render.camera import VirtualCamera
    from simulator.render.capture import CaptureService
    from simulator.render.webgl.renderer import WebGLRenderer

    world, state = make_contract_rig()
    panel_url, panel_server, panel_thread = start_panel_server_thread(world)
    capture = CaptureService(
        world, state, VirtualCamera(), WebGLRenderer(page_url=lambda: panel_url + "/capture.html")
    )

    async def _run():
        await asyncio.to_thread(capture.render_jpeg)
        return await asyncio.to_thread(capture.render)

    try:
        _collect_frame(asyncio.run(_run()), world, "raster")
    finally:
        panel_server.should_exit = True
        panel_thread.join(timeout=10)


def _pathtrace() -> None:
    from simulator.render.camera import VirtualCamera
    from simulator.render.capture import CaptureService
    from simulator.render.webgl.renderer import WebGLRenderer

    async def _run():
        world, state = make_contract_rig()
        panel_url, _panel_task, _panel_server = await start_panel_server(world)
        capture = CaptureService(
            world,
            state,
            VirtualCamera(),
            WebGLRenderer(page_url=lambda: panel_url + "/capture.html", engine="pathtrace", pt_samples=8),
        )
        await asyncio.to_thread(capture.render_jpeg)
        return world, await asyncio.to_thread(capture.render)

    world, image = asyncio.run(_run())
    _collect_frame(image, world, "pathtrace")


def _optix() -> None:
    import asyncio

    from simulator.render.camera import VirtualCamera
    from simulator.render.capture import CaptureService
    from simulator.render.optix.renderer import OptixRenderer

    world, state = make_contract_rig()
    capture = CaptureService(world, state, VirtualCamera(), OptixRenderer("quality"))

    async def _run():
        await asyncio.to_thread(capture.prepare)
        return await asyncio.to_thread(capture.render)

    _collect_frame(asyncio.run(_run()), world, "optix")


def main() -> None:
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if which in ("all", "raster"):
        _raster()
    if which in ("all", "pathtrace"):
        _pathtrace()
    if which in ("all", "optix"):
        _optix()
    compiled = _store().profile_for(WAYPOINT, "PURPLE")
    print(f"\nPURPLE 编译档案: {compiled}")


if __name__ == "__main__":
    main()
