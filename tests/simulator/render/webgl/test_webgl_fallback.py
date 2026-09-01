"""webgl_available 分级降级编排测试（#925 / ADR 0025 / #1150）：纯注入、全环境可跑。

probe 经 `webgl_available(probe=)` 注入缝替换为脚本化替身（按调用序返回
capability dict、记录每次 launch_args），只锁编排行为：raster 硬件 WebGL2
不可用 → 以 SWIFTSHADER_LAUNCH_ARGS 重探并取第二次结果；pathtrace / 显式
launch_args / 硬件可用时不重探；探测抛 SimulatorError（后端故障）原样传播
不降级（ADR 0025 决策 2）。capability dict 字面量即 JS↔Python 公开契约
（`window.__renderCapabilities`）；SwiftShader 档真浏览器可用性由
test_webgl_available.py 的 GPU 用例守护，两层合取覆盖降级链。
"""

from __future__ import annotations

import pytest

from simulator.render.availability import CODE_OK, CODE_WEBGL2_MISSING
from simulator.render.webgl.available import SWIFTSHADER_LAUNCH_ARGS
from simulator.render.webgl.available import webgl_available as probe_webgl
from simulator.world.errors import SimulatorError

# capability dict 字面量 = JS↔Python 公开契约字段（capture.js __renderCapabilities）
_HW_WEBGL2_MISSING = {"webgl2": False, "pathtrace": False, "renderer": None, "reason": "WebGL2 上下文不可用"}
_HW_RASTER_OK = {"webgl2": True, "pathtrace": False, "renderer": "NVIDIA GeForce RTX 5060", "reason": ""}
_SW_RASTER_OK = {"webgl2": True, "pathtrace": False, "renderer": "ANGLE (SwiftShader) Direct3D11", "reason": ""}


def _scripted_probe(script: list[dict], seen_args: list[list[str] | None]):
    """脚本化探测替身：第 n 次调用返回 script[n]，记录每次 launch_args（None=硬件档）。"""
    steps = iter(range(len(script)))

    def probe(page_url, launch_args, timeout_ms):  # noqa: ANN001, ANN002, ANN003 - 替身签名镜像注入缝契约
        seen_args.append(list(launch_args) if launch_args else None)
        return script[next(steps)]

    return probe


class TestRasterFallback:
    def test_hardware_webgl2_missing_reprobes_swiftshader_and_uses_second_result(self):
        """降级链（原 #925 monkeypatch 用例迁移，#1150 改注入缝）：硬件档不可用
        → SwiftShader flags 重探，结果取第二次探测（renderer 透传 SwiftShader 档）。"""
        seen: list[list[str] | None] = []
        result = probe_webgl(
            lambda: "http://127.0.0.1:9/capture.html",
            "raster",
            probe=_scripted_probe([_HW_WEBGL2_MISSING, _SW_RASTER_OK], seen),
        )
        assert seen == [None, list(SWIFTSHADER_LAUNCH_ARGS)]
        assert result.available
        assert result.code == CODE_OK
        assert result.details["renderer"] == _SW_RASTER_OK["renderer"]

    def test_swiftshader_tier_unavailable_reports_second_result(self):
        """两档皆不可用：unavailable 取第二次（SwiftShader 档）探测的 reason。"""
        seen: list[list[str] | None] = []
        sw_missing = {"webgl2": False, "pathtrace": False, "renderer": None, "reason": "SwiftShader 亦无 WebGL2"}
        result = probe_webgl(
            lambda: "http://127.0.0.1:9/capture.html",
            "raster",
            probe=_scripted_probe([_HW_WEBGL2_MISSING, sw_missing], seen),
        )
        assert seen == [None, list(SWIFTSHADER_LAUNCH_ARGS)]
        assert not result.available
        assert result.code == CODE_WEBGL2_MISSING
        assert result.reason == "SwiftShader 亦无 WebGL2"

    def test_probe_backend_fault_propagates_without_reprobe(self):
        """后端故障不降级（ADR 0025 决策 2）：probe 抛 SimulatorError 原样传播，无第二次探测。"""
        seen: list[list[str] | None] = []

        def faulting_probe(page_url, launch_args, timeout_ms):  # noqa: ANN001, ANN002, ANN003
            seen.append(list(launch_args) if launch_args else None)
            raise SimulatorError("headless Edge 拉起失败（后端故障，不降级）")

        with pytest.raises(SimulatorError, match="后端故障"):
            probe_webgl(lambda: "http://127.0.0.1:9/capture.html", "raster", probe=faulting_probe)
        assert seen == [None]


class TestNoReprobeConditions:
    def test_hardware_available_returns_without_reprobe(self):
        """硬件可用直接返回：单次探测，details 透传硬件 renderer 证据。"""
        seen: list[list[str] | None] = []
        result = probe_webgl(
            lambda: "http://127.0.0.1:9/capture.html",
            "raster",
            probe=_scripted_probe([_HW_RASTER_OK], seen),
        )
        assert seen == [None]
        assert result.available
        assert result.details["renderer"] == _HW_RASTER_OK["renderer"]

    def test_explicit_launch_args_probe_single_pass(self):
        """显式 launch_args 跳过分级（单次以指定参数探测，测试 SwiftShader 专用）。"""
        seen: list[list[str] | None] = []
        result = probe_webgl(
            lambda: "http://127.0.0.1:9/capture.html",
            "raster",
            launch_args=SWIFTSHADER_LAUNCH_ARGS,
            probe=_scripted_probe([_HW_WEBGL2_MISSING], seen),
        )
        assert seen == [list(SWIFTSHADER_LAUNCH_ARGS)]
        assert not result.available
        assert result.code == CODE_WEBGL2_MISSING

    def test_pathtrace_never_reprobes_swiftshader(self):
        """SwiftShader 只进 raster：pathtrace 硬件不可用直接返回，不重探。"""
        seen: list[list[str] | None] = []
        result = probe_webgl(
            lambda: "http://127.0.0.1:9/capture.html",
            "pathtrace",
            probe=_scripted_probe([_HW_WEBGL2_MISSING], seen),
        )
        assert seen == [None]
        assert not result.available
        assert result.code == CODE_WEBGL2_MISSING
