# SPDX-License-Identifier: Apache-2.0
"""WebGL 任务卡纹理增量同步测试（webgl/renderer.py，L1：fake browser 记录更新）。

#960：renderer 维护 {slot: fingerprint} 已发送表——首帧（prepare 后表为空）全量
下发、内容不变的后续帧 updates 为空（零重复 RGB 传输）、换图后下一帧只发变化槽、
浏览器任务失败不提前提交指纹（下一帧重发）。替身只伪造浏览器 I/O 边界
（HeadlessBrowser 换成记录型 fake），快照组装走生产 RenderState.snapshot；
真实 GPU 出图的方向语义由 test_webgl_renderer.py / test_pathtrace_renderer.py 锁。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # 复用 render_testkit（同 conftest 先例）

from render_testkit import make_render_state  # noqa: E402

from simulator.render.camera import VirtualCamera  # noqa: E402
from simulator.render.webgl import renderer as renderer_module  # noqa: E402
from simulator.render.webgl.renderer import WebGLRenderer  # noqa: E402
from simulator.world.layout import default_world  # noqa: E402


class RecordingBrowser:
    """记录型 fake 浏览器（只伪造 I/O：capture 返回最小 JPEG 字节并记录入参）。"""

    def __init__(self, page_url, timeout_ms=10_000, launch_args=None) -> None:
        self.calls: list[tuple[object, tuple]] = []
        self.fail_next = False
        self._jpeg = _tiny_jpeg()

    def start(self) -> None:
        return None

    def close(self) -> None:
        return None

    def capture(self, payload, updates=()):
        self.calls.append((payload, tuple(updates)))
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("浏览器任务失败（注入）")
        return self._jpeg


def _tiny_jpeg() -> bytes:
    ok, buffer = cv2.imencode(".jpg", np.full((8, 8, 3), 128, dtype=np.uint8))
    assert ok
    return buffer.tobytes()


def _png_bytes(image: np.ndarray) -> bytes:
    ok, buffer = cv2.imencode(".png", image)
    assert ok
    return buffer.tobytes()


@pytest.fixture()
def fake_browser(monkeypatch):
    """把 renderer 模块的 HeadlessBrowser 换成记录型替身（返回 fake 实例供断言）。"""
    created: list[RecordingBrowser] = []

    def factory(page_url, timeout_ms=10_000, launch_args=None):
        browser = RecordingBrowser(page_url, timeout_ms, launch_args)
        created.append(browser)
        return browser

    monkeypatch.setattr(renderer_module, "HeadlessBrowser", factory)
    return lambda: created[0]


def test_first_frame_full_then_unchanged_frames_send_nothing(fake_browser) -> None:
    """首帧全量（已发送表为空 → 2 卡全发）；内容不变的后续帧 updates 为空。"""
    world = default_world(seed=42)
    state = make_render_state()
    camera = VirtualCamera()
    renderer = WebGLRenderer(page_url=lambda: "http://127.0.0.1/capture.html", engine="raster")

    renderer.render_jpeg(state.snapshot(world, camera))  # 首帧
    renderer.render_jpeg(state.snapshot(world, camera))  # 同内容帧
    renderer.render_jpeg(state.snapshot(world, camera))  # 再来一帧

    browser = fake_browser()
    assert len(browser.calls) == 3
    first_payload, first_updates = browser.calls[0]
    card_updates = [u for u in first_updates if hasattr(u.ref, "slot_index")]
    surface_updates = [u for u in first_updates if hasattr(u.ref, "id")]
    assert [u.ref.slot_index for u in card_updates] == [1, 2]  # 首帧全量
    assert surface_updates  # 默认表面纹理也在首帧下发
    # updates 只携带 base64 RGB + ref 身份，payload 只携带 refs
    assert all(hasattr(u, "rgb_b64") and u.rgb_b64 for u in card_updates)
    assert [ref.slot_index for ref in first_payload.card_texture_refs] == [1, 2]
    assert browser.calls[1][1] == ()  # 次帧零重复传输
    assert browser.calls[2][1] == ()
    renderer.close()


def test_changed_card_resends_only_that_slot(fake_browser) -> None:
    """换图后下一帧只发变化槽（1 条 update），未变槽不重发——命中新内容。"""
    world = default_world(seed=42)
    state = make_render_state()
    camera = VirtualCamera()
    renderer = WebGLRenderer(page_url=lambda: "http://127.0.0.1/capture.html", engine="raster")
    renderer.render_jpeg(state.snapshot(world, camera))

    world.set_card_image(1, _png_bytes(np.full((10, 10, 3), (5, 6, 7), dtype=np.uint8)))
    renderer.render_jpeg(state.snapshot(world, camera))

    browser = fake_browser()
    changed_updates = browser.calls[1][1]
    card_updates = [u for u in changed_updates if hasattr(u.ref, "slot_index")]
    assert [u.ref.slot_index for u in card_updates] == [1]  # 只发变化槽
    # 同图再一帧：又回到零传输（新指纹已提交）
    renderer.render_jpeg(state.snapshot(world, camera))
    assert browser.calls[2][1] == ()
    renderer.close()


def test_browser_failure_does_not_commit_fingerprint(fake_browser) -> None:
    """浏览器任务失败不提前提交指纹：失败帧抛错原样透出，下一帧自动重发更新。"""
    world = default_world(seed=42)
    state = make_render_state()
    camera = VirtualCamera()
    renderer = WebGLRenderer(page_url=lambda: "http://127.0.0.1/capture.html", engine="raster")

    browser = fake_browser()
    browser.fail_next = True
    with pytest.raises(RuntimeError, match="浏览器任务失败"):
        renderer.render_jpeg(state.snapshot(world, camera))
    assert len(browser.calls) == 1
    # 下一帧重发全量（失败帧的指纹未提交）
    renderer.render_jpeg(state.snapshot(world, camera))
    card_updates = [u for u in browser.calls[1][1] if hasattr(u.ref, "slot_index")]
    assert [u.ref.slot_index for u in card_updates] == [1, 2]
    renderer.close()
