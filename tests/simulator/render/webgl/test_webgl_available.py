"""WebGL 能力探测测试（#925 / ADR 0025）：真实 headless Edge 读出图页 capability。

覆盖：硬件 raster、硬件 pathtrace、SwiftShader raster（显式 flags 单次探测）、
SwiftShader 对 pathtrace 的物理排除（软件渲染器一帧分钟级，capability 层拒绝）。
断言按「任何有 Edge 的环境都成立」表述：raster（含 SwiftShader 链）恒可用；
pathtrace 在硬件渲染器上可用、在软件渲染器上必须 pathtrace_unsupported。

skipif 守卫与 GPU 串行组同 test_webgl_renderer.py（见 tests/AGENTS.md 登记）。
"""

from __future__ import annotations

import pytest
from render_testkit import (
    start_panel_server_thread,
    stop_panel_server_thread,
    webgl_available,
)

from simulator.render.availability import (
    CODE_OK,
    CODE_PATHTRACE_UNSUPPORTED,
    CODE_WEBGL2_MISSING,
)
from simulator.render.webgl.available import SWIFTSHADER_LAUNCH_ARGS
from simulator.render.webgl.available import webgl_available as probe_webgl
from simulator.world.layout import default_world

pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="WebGL 能力探测需 playwright + 系统 Edge（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group("render_gpu"),  # 真 headless 浏览器用例：GPU 串行组（#902；#926 统一 render_gpu 组）
    pytest.mark.webgl_gpu,
]


@pytest.fixture(scope="module")
def capture_page_url():
    """面板线程版服务（module 级共享）：出图页由面板静态托管，探测临时页面指向它。"""
    url, server, thread = start_panel_server_thread(default_world(seed=42))
    yield lambda: f"{url}/capture.html"
    stop_panel_server_thread(server, thread)


class TestHardwareProbe:
    def test_raster_available_with_renderer_evidence(self, capture_page_url):
        result = probe_webgl(capture_page_url, "raster")
        assert result.available
        assert result.code == CODE_OK
        assert result.details["renderer"]  # JS capability 的 renderer 字符串作证据

    def test_pathtrace_on_default_hardware_launch(self, capture_page_url):
        """默认（硬件）启动的 pathtrace 探测：硬件渲染器可用或明确报扩展缺失。"""
        result = probe_webgl(capture_page_url, "pathtrace")
        assert result.available or result.code in (CODE_PATHTRACE_UNSUPPORTED, CODE_WEBGL2_MISSING)
        if result.available:
            # 可用即必是硬件渲染器（软件渲染器被 capability 物理排除）
            assert "SwiftShader" not in result.details["renderer"]


class TestSwiftShaderProbe:
    def test_swiftshader_raster_available(self, capture_page_url):
        """显式 SwiftShader flags 单次探测：软渲染 raster 可用（auto 链末档）。"""
        result = probe_webgl(capture_page_url, "raster", launch_args=SWIFTSHADER_LAUNCH_ARGS)
        assert result.available
        assert "SwiftShader" in result.details["renderer"]

    def test_swiftshader_excluded_from_pathtrace(self, capture_page_url):
        """物理排除：SwiftShader 下 pathtrace 必须 pathtrace_unsupported（非降级可用）。"""
        result = probe_webgl(capture_page_url, "pathtrace", launch_args=SWIFTSHADER_LAUNCH_ARGS)
        assert not result.available
        assert result.code == CODE_PATHTRACE_UNSUPPORTED
        assert "软件渲染器" in result.reason
        assert "SwiftShader" in result.details["renderer"]


def test_raster_probe_falls_back_to_swiftshader_when_hardware_webgl2_missing(capture_page_url, monkeypatch):
    """raster 分级：硬件 WebGL2 不可用时以 SwiftShader flags 重探并可用（降级链）。"""
    import simulator.render.webgl.available as available_module

    real_probe = available_module._probe
    seen_args: list[list[str] | None] = []

    def fake_probe(page_url, launch_args, timeout_ms):
        seen_args.append(list(launch_args) if launch_args else None)
        if launch_args is None:  # 硬件档：模拟 GPU 被封锁 → WebGL2 不可用
            return {"webgl2": False, "pathtrace": False, "renderer": None, "reason": "WebGL2 上下文不可用"}
        return real_probe(page_url, launch_args, timeout_ms)  # SwiftShader 档走真实浏览器

    monkeypatch.setattr(available_module, "_probe", fake_probe)
    result = probe_webgl(capture_page_url, "raster")
    assert result.available  # 硬件失败 → SwiftShader 末档救回
    assert seen_args == [None, ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]]
    assert "SwiftShader" in result.details["renderer"]
