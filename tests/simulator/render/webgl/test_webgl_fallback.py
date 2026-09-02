# SPDX-License-Identifier: Apache-2.0
"""webgl_available 分级降级编排测试（#925 / ADR 0025 / #1150）：纯注入、全环境可跑。

probe 经 `webgl_available(probe=)` 注入缝替换为脚本化替身（按调用序返回
capability dict、记录每次 launch_args），只锁编排行为：raster 硬件 WebGL2
不可用 → 以 SWIFTSHADER_LAUNCH_ARGS 重探并取第二次结果；pathtrace / 显式
launch_args / 硬件可用时不重探；探测抛 SimulatorError（后端故障）原样传播
不降级（ADR 0025 决策 2）。capability dict 字面量即 JS↔Python 公开契约
（`window.__renderCapabilities`）；SwiftShader 档真浏览器可用性由
test_webgl_available.py 的 GPU 用例守护，两层合取覆盖降级链。

#1095 误分类回归：缺省 `_probe` 对 playwright 原始异常的分类（`_is_edge_missing`）
经替换公开 `HeadlessBrowser`（只伪造浏览器 I/O）走真实生产分类路径锁定——
「Edge 可执行缺失」→ edge_missing；「Edge 已装但拉起故障（文案含 msedge
却不含 Executable doesn't exist）」→ SimulatorError 后端故障不降级。
"""

from __future__ import annotations

import pytest

from simulator.render.availability import CODE_EDGE_MISSING, CODE_OK, CODE_WEBGL2_MISSING
from simulator.render.webgl.available import SWIFTSHADER_LAUNCH_ARGS
from simulator.render.webgl.available import webgl_available as probe_webgl
from simulator.world.errors import SimulatorError

# playwright 报错文案（driver coreBundle.js 实证，见 #1095 复查）：缺失侧 L32887
# 抛 `Executable doesn't exist at <path>`；拉起故障侧 L56857 重写为
# `${e.message} Failed to launch browser.${log}`，log 含 L8900 的
# `<launching> ...\\Microsoft\\Edge\\Application\\msedge.exe ...` 启动命令行回显
# ——故「已装但拉起失败」的文案含 msedge 却不含 Executable doesn't exist。
_MSEDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
_MSG_EXECUTABLE_MISSING = f"Executable doesn't exist at {_MSEDGE_EXE}"
_MSG_LAUNCH_CRASH = (
    "Error while launching browser\n"
    "Failed to launch browser.\n"
    f"<launching> {_MSEDGE_EXE} --remote-debugging-pipe --no-sandbox"
)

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


def _faulty_browser_factory(fault: Exception):
    """构造 HeadlessBrowser 替身：start() 抛 fault（只伪造浏览器 I/O，分类走生产实现）。

    #1095：缺省 `_probe` 在浏览器替身上跑真实分类逻辑（`_is_edge_missing`），
    与 testkit 的 FakeJpegRenderer 同一纪律——fake 只伪造 I/O，不复制生产数学。
    """

    class _FaultyBrowser:
        def __init__(self, page_url, timeout_ms=None, launch_args=None):  # noqa: ANN001, ANN002, ANN003
            self.page_url = page_url
            self.launch_args = list(launch_args) if launch_args else []
            self.closed = False

        def start(self):
            raise fault

        def evaluate(self, expression):  # noqa: ANN001 - 替身镜像 HeadlessBrowser 签名
            raise AssertionError("不应走到 evaluate：start 已抛错")

        def close(self):
            self.closed = True

    return _FaultyBrowser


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


class TestEdgeMissingClassification:
    """playwright 原始异常 → edge_missing / 后端故障 的分类（#1095 回归，走公开接口）。

    缺省 `webgl_available`（不注入 probe）走真实 `_probe` → `_is_edge_missing`
    分类路径；此处只把公开类 `HeadlessBrowser` 换成抛指定异常的替身（只伪造
    浏览器 I/O，不 monkeypatch 私有函数 #1150），并跳过 playwright 在场检查
    （CI 无 webgl extra：`sync_playwright` 为 None 会提前返回 playwright_missing）。
    """

    def _install_faulty_browser(self, monkeypatch: pytest.MonkeyPatch, fault: Exception) -> None:
        monkeypatch.setattr("simulator.render.webgl.browser.sync_playwright", object())
        monkeypatch.setattr(
            "simulator.render.webgl.browser.HeadlessBrowser",
            _faulty_browser_factory(fault),
        )

    def test_executable_missing_is_edge_missing(self, monkeypatch):
        """Edge 可执行缺失（`Executable doesn't exist` 文案）→ edge_missing（缺失侧覆盖不变）。"""
        self._install_faulty_browser(monkeypatch, FileNotFoundError(_MSG_EXECUTABLE_MISSING))
        result = probe_webgl(lambda: "http://127.0.0.1:9/capture.html", "raster")
        assert not result.available
        assert result.code == CODE_EDGE_MISSING
        assert "系统 Edge 缺失" in result.reason

    def test_installed_edge_launch_fault_is_backend_fault_not_edge_missing(self, monkeypatch):
        """#1095 回归：已装 Edge 但拉起故障（文案含 msedge、无 Executable doesn't exist）
        → 后端故障抛 SimulatorError，不得误判 edge_missing（ADR 0025 决策 2 不降级）。"""
        self._install_faulty_browser(monkeypatch, PermissionError(_MSG_LAUNCH_CRASH))
        with pytest.raises(SimulatorError, match="后端故障"):
            probe_webgl(lambda: "http://127.0.0.1:9/capture.html", "raster")
