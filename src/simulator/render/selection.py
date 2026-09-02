# SPDX-License-Identifier: Apache-2.0
"""CAPTURE 渲染后端启动期选择（#925 / ADR 0025：分级后端唯一选择入口）。

`select_capture_renderer(config, page_url, initial_snapshot)` 按配置与**真实能力
探测**选出 CAPTURE adapter，返回**冻结结果** `RendererSelection`（已完成 prepare
的 renderer + 最终后端身份/档位——auto 链降级后面板/运行时档位服务才知道真正
选了谁）。选择只发生在启动期——运行期无切换 backend API（OptiX 档位内热切归
render/optix/profile_service.py，#961）；改 backend/engine/profile 重启生效
（ADR 0025）。

候选链（backend = simulator.yaml `render.backend`）：

- `optix`（严格）：只探 OptiX，unavailable 立即 SimulatorError，不 fallback；
- `webgl`（严格）：严格用 `render.webgl.engine` 指定引擎（raster 探测内含
  SwiftShader 末档；pathtrace 探测只走硬件——软件渲染被物理排除），
  unavailable 立即失败；
- `auto`：engine=pathtrace → OptiX → WebGL pathtrace（硬件）→ WebGL raster
  （硬件后再 SwiftShader）；engine=raster → OptiX → WebGL raster。全部
  unavailable 才报错（错误信息逐档列出 code 与原因）。

铁律（ADR 0025 决策 2）：probe 判可用之后的**构造/prepare 失败 = 后端故障**，
原样抛出不尝试下一档（半初始化 adapter 先 close 再传播，不留泄漏资源）。

依赖注入：默认 probes/factories 为真实实现（模块级名字，调用时解析——runner
装配测试可经 monkeypatch 替换，同 `runner_module.WebGLRenderer` 既有模式）；
单元测试经 `probes=`/`factories=` 显式注入，不 monkeypatch 私有函数。
probes 契约：`{"optix": () -> Availability, "webgl": (engine) -> Availability}`；
factories 契约：`{"optix": (profile) -> SceneRenderer,
"webgl": (page_url, engine, pt_samples) -> SceneRenderer}`。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from simulator.config.mount import RenderConfig
from simulator.render.availability import Availability
from simulator.render.optix.available import optix_available
from simulator.render.renderer import SceneRenderer
from simulator.render.snapshot import RenderSnapshot
from simulator.render.webgl.available import webgl_available
from simulator.world.errors import SimulatorError


@dataclass(frozen=True, slots=True)
class RendererSelection:
    """CAPTURE 后端选择结果（#961）：冻结值对象，面板/档位服务的身份真源。

    - backend：最终胜出的后端身份（auto 降级后的真值，非配置意图）；
    - renderer：已完成 prepare 的 adapter（直接可出图）；
    - profile：OptiX 命名档；仅 backend=optix 非空。WebGL 的 raster/pathtrace
      身份仍由既有 config/renderer 管理，不伪装成 OptiX 档位。
    """

    backend: Literal["optix", "webgl"]
    renderer: SceneRenderer
    profile: str | None


def _default_optix_factory(profile: str) -> SceneRenderer:
    """默认 OptiX 工厂（懒导入：未装 optix extra 的环境 import 本模块不受影响）。"""
    from simulator.render.optix.renderer import OptixRenderer

    return OptixRenderer(profile)


def _default_webgl_factory(page_url: Callable[[], str], engine: str, pt_samples: int) -> SceneRenderer:
    from simulator.render.webgl.renderer import WebGLRenderer

    return WebGLRenderer(page_url=page_url, engine=engine, pt_samples=pt_samples)


def _candidate_chain(config: RenderConfig) -> tuple[tuple[Literal["optix", "webgl"], str | None], ...]:
    """配置 → 候选链（("optix", None) / ("webgl", engine)，顺序即优先级）。"""
    if config.backend == "optix":
        return (("optix", None),)
    if config.backend == "webgl":
        return (("webgl", config.webgl.engine),)
    if config.webgl.engine == "pathtrace":
        return (("optix", None), ("webgl", "pathtrace"), ("webgl", "raster"))
    return (("optix", None), ("webgl", "raster"))


def _probe_label(backend: str, engine: str | None) -> str:
    return backend if engine is None else f"webgl/{engine}"


def select_capture_renderer(
    config: RenderConfig,
    page_url: Callable[[], str],
    initial_snapshot: RenderSnapshot,
    *,
    probes: Mapping[str, Callable] | None = None,
    factories: Mapping[str, Callable] | None = None,
) -> RendererSelection:
    """按配置与能力探测选出 CAPTURE adapter（返回冻结选择结果，失败显式抛错）。

    严格模式（backend=optix/webgl）：指定档 unavailable 立即 SimulatorError；
    auto 模式：沿候选链逐档探测，only-unavailable 才降级，全不可用报错。
    probe 可用后构造/prepare 失败原样抛出（先 close 半初始化 adapter）。
    成功分支构造 `RendererSelection`（auto 降级后的真后端身份 + OptiX 档名）。
    """
    if probes is not None:
        resolved_probes = dict(probes)
    else:
        # 默认真实探测（调用时解析模块名，装配测试可 monkeypatch）：webgl 探测
        # 需要 page_url（临时出图页指向面板），在选择器内绑定为 (engine) 单参形态
        resolved_probes = {"optix": optix_available, "webgl": lambda engine: webgl_available(page_url, engine)}
    resolved_factories = (
        dict(factories)
        if factories is not None
        else {
            "optix": _default_optix_factory,
            "webgl": _default_webgl_factory,
        }
    )
    strict = config.backend != "auto"
    failures: list[str] = []
    for backend, engine in _candidate_chain(config):
        probe: Availability = resolved_probes[backend]() if backend == "optix" else resolved_probes[backend](engine)
        label = _probe_label(backend, engine)
        if not probe.available:
            if strict:
                raise SimulatorError(
                    f"render.backend = {config.backend!r} 指定的渲染后端不可用："
                    f"{label} {probe.code}（{probe.reason}）——严格模式不降级"
                )
            failures.append(f"{label}：{probe.code}（{probe.reason}）")
            continue
        if backend == "optix":
            renderer = resolved_factories["optix"](config.optix_profile)
            profile: str | None = config.optix_profile
        else:
            renderer = resolved_factories["webgl"](page_url, engine, config.webgl.pt_samples)
            profile = None
        try:
            renderer.prepare(initial_snapshot)
        except Exception:
            # 后端故障：不试下一档；释放半初始化 adapter 的外部资源后原样传播
            renderer.close()
            raise
        return RendererSelection(backend=backend, renderer=renderer, profile=profile)
    raise SimulatorError(
        "无可用 CAPTURE 渲染后端（render.backend=auto 已穷尽候选链）：\n  - " + "\n  - ".join(failures)
    )
