# SPDX-License-Identifier: Apache-2.0
"""WebGL 后端能力探测（#925 / ADR 0025：启动临时页面读取 JS 能力对象）。

`webgl_available(page_url, engine)` 是 selection（render/selection.py）的默认
WebGL 探测入口：经 HeadlessBrowser 拉起临时出图页，读取
`window.__renderCapabilities`（capture.js 在页面加载时探测 WebGL2 / 浮点扩展 /
renderer 字符串，见其注释）后**完整关闭**浏览器。判定依据是真实浏览器上下文
能力，不是「Edge 可执行文件存在」。

分级（ADR 0025）：

- `engine="pathtrace"`：只探测硬件路径（SwiftShader 等软件渲染器被出图页
  capability 物理排除——软渲染路径追踪一帧分钟级，不可用而非可降级）；
- `engine="raster"`：先硬件；硬件 WebGL2 不可用（GPU 被封锁/驱动异常等）再以
  SwiftShader flags 重探——SwiftShader 只进 raster；
- 显式传 `launch_args`（如 `SWIFTSHADER_LAUNCH_ARGS`）时跳过分级，单次以指定
  参数探测（测试 SwiftShader 专用）。

分类（结构见 render/availability.py）：playwright 缺失 → `playwright_missing`；
Edge 可执行缺失 → `edge_missing`；WebGL2 上下文不可用 →
`webgl2_missing`；pathtrace 引擎但浮点扩展缺失/软件渲染器 →
`pathtrace_unsupported`。**页面加载成功后的 shader 初始化异常、能力对象结构
非法、非 Edge 缺失的浏览器故障 → 抛 SimulatorError**（后端故障不降级，
ADR 0025 决策 2；#1095：已装 Edge 拉起失败按后端故障处理，不再误判
edge_missing）。
"""

from __future__ import annotations

from collections.abc import Callable

from simulator.render.availability import (
    CODE_EDGE_MISSING,
    CODE_PATHTRACE_UNSUPPORTED,
    CODE_PLAYWRIGHT_MISSING,
    CODE_WEBGL2_MISSING,
    Availability,
)
from simulator.world.errors import SimulatorError

# SwiftShader 软件渲染启动参数（Chromium 口径：ANGLE 后端切 SwiftShader +
# 允许软件 WebGL——新版本 Chromium 默认禁用软件 WebGL，须显式开启）
SWIFTSHADER_LAUNCH_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]

# 出图页能力对象契约（capture.js __renderCapabilities 字段）
_CAPABILITY_FIELDS = ("webgl2", "pathtrace", "renderer", "reason")

# 探测超时（毫秒）：临时页面冷启动（Edge 拉起 + three.js 场景构建）比单帧出图宽
_PROBE_TIMEOUT_MS = 30_000

# 探测函数形态（webgl_available(probe=) 注入缝契约：拉起临时出图页读 capability dict）
WebglProbe = Callable[[Callable[[], str], list[str] | None, int], dict]


class _EdgeMissingError(Exception):
    """Edge 可执行缺失的内部信号（webgl_available 转 edge_missing）。"""


def webgl_available(
    page_url: Callable[[], str],
    engine: str,
    launch_args: list[str] | None = None,
    timeout_ms: int = _PROBE_TIMEOUT_MS,
    *,
    probe: WebglProbe | None = None,
) -> Availability:
    """探测 WebGL 出图能力（engine ∈ raster/pathtrace，见模块 docstring 分级）。

    probe 为探测注入缝（#1150，同 selection 的 probes/factories 缝）：缺省走
    真实 `_probe`（含 playwright 在场检查）；注入替身时跳过检查——分级编排
    测试（test_webgl_fallback.py）不依赖浏览器环境，不 monkeypatch 私有函数。
    """
    from simulator.config.mount import RENDER_ENGINES

    if engine not in RENDER_ENGINES:
        raise ValueError(f"engine 必须是 {'/'.join(RENDER_ENGINES)}，得到 {engine!r}")
    if probe is None:
        from simulator.render.webgl.browser import sync_playwright

        if sync_playwright is None:
            return Availability.unavailable(
                CODE_PLAYWRIGHT_MISSING,
                "缺少 playwright：WebGL 渲染需要带 extras 同步依赖"
                "（uv sync --extra speech --extra dev --extra vision --extra webgl）",
            )
        resolved_probe = _probe
    else:
        resolved_probe = probe
    try:
        hardware = resolved_probe(page_url, launch_args, timeout_ms)
    except _EdgeMissingError as exc:
        return Availability.unavailable(CODE_EDGE_MISSING, f"系统 Edge 缺失：{exc}")
    result = _classify(hardware, engine)
    if result.available or launch_args is not None or engine != "raster":
        return result
    # raster 硬件不可用 → SwiftShader 末档探测（只进 raster）
    try:
        software = resolved_probe(page_url, SWIFTSHADER_LAUNCH_ARGS, timeout_ms)
    except _EdgeMissingError as exc:  # 同一可执行，硬件档已拉起过，理论不可达
        return Availability.unavailable(CODE_EDGE_MISSING, f"系统 Edge 缺失：{exc}")
    return _classify(software, engine)


def _probe(page_url: Callable[[], str], launch_args: list[str] | None, timeout_ms: int) -> dict:
    """拉起临时出图页读能力对象并完整关闭；Edge 缺失抛 _EdgeMissingError，其余故障抛 SimulatorError。"""
    from simulator.render.webgl.browser import HeadlessBrowser

    browser = HeadlessBrowser(page_url, timeout_ms=timeout_ms, launch_args=launch_args)
    try:
        browser.start()
        capabilities = browser.evaluate("() => window.__renderCapabilities")
    except SimulatorError:
        raise  # start/evaluate 超时等已定性为浏览器故障
    except Exception as exc:  # noqa: BLE001 - playwright 原始异常分类
        if _is_edge_missing(exc):
            raise _EdgeMissingError(str(exc)) from exc
        raise SimulatorError(f"headless Edge 拉起失败（后端故障，不降级）：{exc}") from exc
    finally:
        browser.close()
    if not isinstance(capabilities, dict) or not all(field in capabilities for field in _CAPABILITY_FIELDS):
        raise SimulatorError(
            f"出图页能力对象 __renderCapabilities 缺失或结构非法（期望字段 {_CAPABILITY_FIELDS}，"
            f"得到 {capabilities!r}）——页面契约被破坏"
        )
    return capabilities


def _is_edge_missing(exc: Exception) -> bool:
    """playwright 报错是否为 Edge 可执行缺失（按报错文案精确识别，#1095）。

    只认 `Executable doesn't exist`（driver executablePathOrDie 的缺失信号）：
    裸 `msedge` 子串分支已删除——已装 Edge 但拉起故障（策略损坏/更新坏档/
    权限/杀软拦截）时 playwright 把启动命令行回显进报错（`<launching>
    ...\\msedge.exe ...`），文案必含 msedge，会被误判为「未安装」而降级；缺失
    侧本就被精确分支覆盖，msedge 分支对缺失侧冗余、对故障侧有害。
    """
    return "Executable doesn't exist" in str(exc)


def _classify(capabilities: dict, engine: str) -> Availability:
    """能力对象 + 引擎 → Availability（details 带 renderer 字符串证据）。"""
    details = {"renderer": capabilities["renderer"]} if capabilities["renderer"] else {}
    if not capabilities["webgl2"]:
        return Availability.unavailable(CODE_WEBGL2_MISSING, capabilities["reason"], details)
    if engine == "pathtrace" and not capabilities["pathtrace"]:
        return Availability.unavailable(CODE_PATHTRACE_UNSUPPORTED, capabilities["reason"], details)
    return Availability.ok(details)
