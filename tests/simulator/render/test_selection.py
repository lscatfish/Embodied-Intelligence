# SPDX-License-Identifier: Apache-2.0
"""select_capture_renderer 选择矩阵测试（#925/#961 / ADR 0025）：表驱动覆盖
全部配置/能力组合、严格模式、only-unavailable 降级、prepare 故障不降级、清理，
以及冻结结果 RendererSelection 的身份断言（auto 降级后的真后端 + OptiX 档名）。

probes/factories 全部注入替身（工单：测试注入 probe/factory，不 monkeypatch 私有
函数）——本文件不触碰真实 OptiX/WebGL 探测与渲染器。
"""

from __future__ import annotations

import pytest
from render_testkit import make_render_state

from simulator.config.mount import DEFAULT_OPTIX_PROFILE, RenderConfig, WebGLRenderConfig
from simulator.render.availability import CODE_OK, Availability
from simulator.render.renderer import SceneRenderer
from simulator.render.selection import RendererSelection, select_capture_renderer
from simulator.world.errors import SimulatorError

# 各不可用码代表值（覆盖不同失败类别）
_OPTIX_FAIL = Availability.unavailable("not_installed", "未安装 wheel")
_PT_FAIL = Availability.unavailable("pathtrace_unsupported", "软件渲染器")
_RASTER_FAIL = Availability.unavailable("webgl2_missing", "WebGL2 不可用")


class RecordingRenderer(SceneRenderer):
    """记录 prepare/close 的替身（可注入 prepare 失败）。"""

    def __init__(self, tag: str, fail_prepare: bool = False) -> None:
        self.tag = tag
        self.fail_prepare = fail_prepare
        self.prepare_calls = 0
        self.close_calls = 0

    def prepare(self, snapshot) -> None:  # noqa: ANN001 - RenderSnapshot 类型标注省略（替身）
        self.prepare_calls += 1
        if self.fail_prepare:
            raise RuntimeError(f"{self.tag} prepare 失败（后端故障）")

    def render(self, snapshot) -> None:  # noqa: ANN001
        raise AssertionError("选择矩阵测试不渲染")

    def close(self) -> None:
        self.close_calls += 1


def _probes(
    optix: Availability = _OPTIX_FAIL, pathtrace: Availability = _PT_FAIL, raster: Availability = Availability.ok()
):
    """注入用探测替身：webgl 探测按 engine 参数返回对应结果。"""
    results = {"pathtrace": pathtrace, "raster": raster}
    return {"optix": lambda: optix, "webgl": lambda engine: results[engine]}


def _factories(record: list):
    """注入用工厂替身：记录调用参数，返回 RecordingRenderer。"""

    def optix_factory(profile: str) -> RecordingRenderer:
        renderer = RecordingRenderer(f"optix:{profile}")
        record.append(renderer)
        return renderer

    def webgl_factory(page_url, engine: str, pt_samples: int) -> RecordingRenderer:
        renderer = RecordingRenderer(f"webgl:{engine}:{pt_samples}")
        record.append(renderer)
        return renderer

    return {"optix": optix_factory, "webgl": webgl_factory}


def _select(config: RenderConfig, probes=None, factories=None) -> RendererSelection:
    return select_capture_renderer(
        config,
        page_url=lambda: "http://127.0.0.1:9/capture.html",
        initial_snapshot=object(),  # 替身不消费快照内容
        probes=probes if probes is not None else _probes(),
        factories=factories,
    )


def _config(backend: str, engine: str = "pathtrace", profile: str = "balanced") -> RenderConfig:
    return RenderConfig(backend=backend, webgl=WebGLRenderConfig(engine=engine, pt_samples=7), optix_profile=profile)


class TestStrictBackend:
    def test_optix_available_selects_and_prepares(self):
        record: list = []
        selection = _select(_config("optix"), probes=_probes(optix=Availability.ok()), factories=_factories(record))
        assert selection.backend == "optix"
        assert selection.profile == "balanced"  # 档位来自 config.optix_profile
        assert selection.renderer is record[0]
        assert selection.renderer.tag == "optix:balanced"
        assert selection.renderer.prepare_calls == 1  # 返回前已 prepare，调用方无需了解候选链

    def test_optix_unavailable_raises_without_fallback(self):
        record: list = []
        with pytest.raises(SimulatorError, match="not_installed.*严格模式不降级"):
            _select(_config("optix"), probes=_probes(optix=_OPTIX_FAIL), factories=_factories(record))
        assert record == []  # 不可用不构造任何 adapter

    def test_webgl_uses_specified_engine_only(self):
        record: list = []
        selection = _select(
            _config("webgl", engine="pathtrace"),
            probes=_probes(pathtrace=Availability.ok()),
            factories=_factories(record),
        )
        assert selection.backend == "webgl"
        assert selection.profile is None  # WebGL 无 OptiX 档位身份（不伪装）
        assert selection.renderer.tag == "webgl:pathtrace:7"  # 采样数来自 config.webgl.pt_samples

    def test_webgl_pathtrace_unavailable_no_raster_fallback(self):
        record: list = []
        with pytest.raises(SimulatorError, match="webgl/pathtrace.*pathtrace_unsupported.*严格模式"):
            _select(
                _config("webgl", engine="pathtrace"),
                probes=_probes(pathtrace=_PT_FAIL, raster=Availability.ok()),
                factories=_factories(record),
            )
        assert record == []  # 严格模式不降级到 raster

    def test_webgl_raster_unavailable_raises(self):
        with pytest.raises(SimulatorError, match="webgl/raster.*webgl2_missing"):
            _select(_config("webgl", engine="raster"), probes=_probes(raster=_RASTER_FAIL))


class TestAutoFallback:
    def test_auto_prefers_optix(self):
        record: list = []
        selection = _select(_config("auto"), probes=_probes(optix=Availability.ok()), factories=_factories(record))
        assert (selection.backend, selection.profile) == ("optix", "balanced")
        assert len(record) == 1

    def test_auto_default_config_selects_optix_full_resolution(self):
        """缺省 optix 档 = full_resolution（#961 auto 首选默认档）：RenderConfig
        缺省 optix_profile 直达选择链——auto+OptiX 可用时胜出且带默认档名。"""
        record: list = []
        selection = _select(
            RenderConfig(backend="auto"),
            probes=_probes(optix=Availability.ok()),
            factories=_factories(record),
        )
        assert (selection.backend, selection.profile) == ("optix", DEFAULT_OPTIX_PROFILE)
        assert selection.profile == "full_resolution"
        assert selection.renderer.tag == "optix:full_resolution"

    def test_auto_pathtrace_falls_to_webgl_pathtrace(self):
        record: list = []
        selection = _select(
            _config("auto"),
            probes=_probes(optix=_OPTIX_FAIL, pathtrace=Availability.ok()),
            factories=_factories(record),
        )
        assert (selection.backend, selection.profile) == ("webgl", None)  # 降级后真身份
        assert selection.renderer.tag == "webgl:pathtrace:7"

    def test_auto_pathtrace_falls_to_raster(self):
        record: list = []
        selection = _select(
            _config("auto"),
            probes=_probes(optix=_OPTIX_FAIL, pathtrace=_PT_FAIL, raster=Availability.ok()),
            factories=_factories(record),
        )
        assert selection.backend == "webgl"
        assert selection.renderer.tag == "webgl:raster:7"  # SwiftShader 末档在 webgl 探测内部

    def test_auto_raster_engine_skips_pathtrace(self):
        record: list = []

        def webgl_probe(engine: str) -> Availability:
            assert engine == "raster", f"engine=raster 时不得探测 {engine}"
            return Availability.ok()

        selection = _select(
            _config("auto", engine="raster"),
            probes={"optix": lambda: _OPTIX_FAIL, "webgl": webgl_probe},
            factories=_factories(record),
        )
        assert selection.renderer.tag == "webgl:raster:7"

    def test_auto_all_unavailable_lists_every_tier(self):
        record: list = []
        with pytest.raises(SimulatorError, match=r"(?s)not_installed.*pathtrace_unsupported.*webgl2_missing"):
            _select(
                _config("auto"),
                probes=_probes(optix=_OPTIX_FAIL, pathtrace=_PT_FAIL, raster=_RASTER_FAIL),
                factories=_factories(record),
            )
        assert record == []


class TestBackendFault:
    def test_prepare_failure_propagates_and_closes_no_fallback(self):
        record: list = []

        def optix_factory(profile: str) -> RecordingRenderer:
            renderer = RecordingRenderer(f"optix:{profile}", fail_prepare=True)
            record.append(renderer)
            return renderer

        with pytest.raises(RuntimeError, match="后端故障"):
            _select(
                _config("auto"),
                probes=_probes(optix=Availability.ok()),
                factories={"optix": optix_factory, "webgl": _factories(record)["webgl"]},
            )
        # 后端故障不试下一档（未构造 webgl adapter），半初始化 adapter 已 close
        assert len(record) == 1
        assert record[0].close_calls == 1

    def test_factory_construction_failure_propagates(self):
        def optix_factory(profile: str) -> SceneRenderer:
            raise RuntimeError("OptiX 上下文创建失败")

        with pytest.raises(RuntimeError, match="上下文创建失败"):
            _select(
                _config("optix"),
                probes=_probes(optix=Availability.ok()),
                factories={"optix": optix_factory, "webgl": _factories([])["webgl"]},
            )


class TestProbeContract:
    def test_webgl_probe_receives_engine_argument(self):
        seen: list[str] = []

        def webgl_probe(engine: str) -> Availability:
            seen.append(engine)
            return _PT_FAIL if engine == "pathtrace" else Availability.ok()

        _select(_config("auto"), probes={"optix": lambda: _OPTIX_FAIL, "webgl": webgl_probe}, factories=_factories([]))
        assert seen == ["pathtrace", "raster"]  # auto+pathtrace 候选链逐档探测

    def test_default_webgl_probe_receives_page_url_and_engine(self, monkeypatch):
        """默认探测接线回归（#925）：真实 webgl_available 需要 page_url（临时出图页
        回调）——选择器把它绑定为 (engine) 单参形态；曾漏传导致生产 webgl 路径启动
        即 TypeError、runner 静默死亡（run_sim 挂到超时）。"""
        import simulator.render.selection as selection_module

        received: list = []

        def fake_webgl(page_url, engine, launch_args=None, timeout_ms=0):  # noqa: ANN001, ANN002
            received.append((page_url(), engine))
            return Availability.ok()

        monkeypatch.setattr(selection_module, "webgl_available", fake_webgl)
        record: list = []
        selection = select_capture_renderer(
            _config("webgl"),
            page_url=lambda: "http://127.0.0.1:9/capture.html",
            initial_snapshot=object(),
            factories=_factories(record),
        )
        assert received == [("http://127.0.0.1:9/capture.html", "pathtrace")]
        assert selection.renderer.tag == "webgl:pathtrace:7"

    def test_availability_value_object_invariants(self):
        with pytest.raises(ValueError, match="code"):
            Availability(True, "not_installed", "")
        with pytest.raises(ValueError, match="code"):
            Availability(False, CODE_OK, "")
        with pytest.raises(ValueError, match="未知"):
            Availability(True, "bogus_code", "")


def test_selection_uses_real_snapshot_shape():
    """真快照喂选择链（替身工厂）：初始快照原样传给 prepare——ADR 0025 决策 3。"""
    from simulator.render.camera import VirtualCamera
    from simulator.world.layout import default_world

    world = default_world(seed=7)
    snapshot = make_render_state().snapshot(world, VirtualCamera())
    received: list = []

    class SnapshotSpy(SceneRenderer):
        def prepare(self, snap) -> None:  # noqa: ANN001
            received.append(snap)

        def render(self, snap) -> None:  # noqa: ANN001
            raise AssertionError("不渲染")

    selection = select_capture_renderer(
        _config("optix"),
        page_url=lambda: "http://127.0.0.1:9/capture.html",
        initial_snapshot=snapshot,
        probes=_probes(optix=Availability.ok()),
        factories={"optix": lambda profile: SnapshotSpy(), "webgl": lambda *args: SnapshotSpy()},
    )
    assert received == [snapshot]
    assert selection.renderer is not None
