"""仿真 Web 面板 OptiX 档位端点与切换服务测试（#961 / ADR 0025 决策 8）。

三层覆盖：
- 路由层（FastAPI TestClient 直测 create_panel_app）：GET 状态 / POST apply 的
  422（未知档）与 409（非 OptiX 后端）、save/reload 409；
- 服务层（OptixProfileService 直测，全部注入替身 I/O）：apply 候选先就绪再换入
  （同档 no-op、prepare 失败保留旧档且候选关闭）、save 只写 active、reload 走
  同一切换路径、并发切档拒绝（同时只允许一个切档任务）、事件循环不被阻塞
  （阻塞段必须在 to_thread 工作线程执行）；
- CaptureService.replace_renderer 竞态：close 与 replace 竞争不泄漏候选、
  close 后不复活。

渲染链路用 render_testkit（生产 CaptureService + 快照数学 + FakeJpegRenderer
只伪造渲染 I/O）；真实 OptiX 出图语义由 tests/simulator/render/optix/（skipif）
锁定。
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from dataclasses import FrozenInstanceError

import pytest
from fastapi.testclient import TestClient
from render_testkit import FakeJpegRenderer, make_capture_service, make_render_state

from simulator.config.mount import RenderConfig
from simulator.render.optix.profile_service import OptixProfileService
from simulator.render.selection import RendererSelection
from simulator.web.app import create_panel_app
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world

_PROFILES = ("performance", "balanced", "quality", "full_resolution")


class RecordingRenderer(FakeJpegRenderer):
    """记录档名的替身（可注入 prepare 失败 = 模拟后端故障）。"""

    def __init__(self, profile: str, fail_prepare: bool = False) -> None:
        super().__init__()
        self.profile = profile
        self.fail_prepare = fail_prepare

    def prepare(self, snapshot) -> None:  # noqa: ANN001
        if self.fail_prepare:
            raise RuntimeError(f"optix/{self.profile} prepare 失败（后端故障）")
        super().prepare(snapshot)


class _Rig:
    """服务 + 路由双面测试装置：capture/selection 可换绑、factory/config 可注入。

    factory_override 供失败/阻塞场景注入替身（构造注入，不碰私有属性）。
    """

    def __init__(
        self,
        backend: str = "optix",
        profile: str = "full_resolution",
        factory_override: Callable[[str], object] | None = None,
    ) -> None:
        self.world = default_world(seed=42)
        self.state = make_render_state()
        self.capture = make_capture_service(self.world, state=self.state)
        self.initial = RecordingRenderer(profile)
        self.capture.replace_renderer(self.initial)
        self.selection = RendererSelection(backend, self.initial, profile if backend == "optix" else None)
        self.factory_profiles: list[str] = []
        self.saved_profiles: list[str] = []
        self.config = RenderConfig(backend="optix", optix_profile="quality")
        self.service = OptixProfileService(
            lambda: self.capture,
            lambda: self.selection,
            optix_factory=factory_override if factory_override is not None else self._factory,
            load_config=lambda: self.config,
            save_profile=self.saved_profiles.append,
        )

    def _factory(self, profile: str) -> RecordingRenderer:
        # 事件循环红线（#961）：native 构造/prepare 不得在事件循环线程执行——
        # 路由层 to_thread 下放后本替身必在工作线程（无 running loop）
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("optix factory 不得在事件循环线程执行")
        self.factory_profiles.append(profile)
        return RecordingRenderer(profile)

    def client(self) -> TestClient:
        return TestClient(
            create_panel_app(self.world, self.capture, render_state=self.state, optix_profiles=self.service)
        )


@pytest.fixture
def rig() -> _Rig:
    return _Rig()


@pytest.fixture
def webgl_rig() -> _Rig:
    return _Rig(backend="webgl")


# ---------- 路由层：GET 状态 ----------


def test_get_returns_full_view_when_optix(rig) -> None:
    """backend=optix：available=True、active=启动档、saved=文件档、四档清单。"""
    body = rig.client().get("/api/render/optix-profile").json()
    assert body == {
        "available": True,
        "active": "full_resolution",
        "saved": "quality",
        "profiles": list(_PROFILES),
        "switching": False,
    }


def test_get_reports_unavailable_when_backend_not_optix(webgl_rig) -> None:
    """backend=webgl：available=False 且 active=None（档位清单与文件值仍完整回显）。"""
    body = webgl_rig.client().get("/api/render/optix-profile").json()
    assert body["available"] is False
    assert body["active"] is None
    assert body["profiles"] == list(_PROFILES)
    assert body["saved"] == "quality"


# ---------- 路由层：POST apply/save/reload ----------


def test_post_apply_switches_renderer_and_returns_new_view(rig) -> None:
    """合法档 apply → 候选构造 + 帧边界换入 + active/saved 同步回显。"""
    response = rig.client().post("/api/render/optix-profile", json={"profile": "balanced"})
    assert response.status_code == 200
    assert response.json()["active"] == "balanced"
    assert rig.factory_profiles == ["balanced"]
    assert rig.capture.render().shape[:2] == (2048, 3072)  # 新 renderer 在服务（Fake 出图）
    assert rig.initial.close_calls == 1  # 旧实例由 replace 当场关闭


def test_post_apply_same_profile_is_noop(rig) -> None:
    """apply 当前 active 档 = 直接返回视图，不构造候选（无谓的上下文重建）。"""
    response = rig.client().post("/api/render/optix-profile", json={"profile": "full_resolution"})
    assert response.status_code == 200
    assert rig.factory_profiles == []


def test_post_apply_unknown_profile_422(rig) -> None:
    """未知档名（含旧名 reference）→ 422（白名单与 config.mount 同源）。"""
    for bad in ("turbo", "reference"):
        assert rig.client().post("/api/render/optix-profile", json={"profile": bad}).status_code == 422
    assert rig.factory_profiles == []


def test_post_apply_not_optix_409(webgl_rig) -> None:
    """backend 非 optix → 409（运行期 backend 固定，无切换通道）；GET 可见旧状态。"""
    client = webgl_rig.client()
    assert client.post("/api/render/optix-profile", json={"profile": "balanced"}).status_code == 409
    assert client.get("/api/render/optix-profile").json()["available"] is False


def test_save_and_reload_409_when_not_optix(webgl_rig) -> None:
    """save/reload 在非 OptiX 后端同 409。"""
    client = webgl_rig.client()
    assert client.post("/api/render/optix-profile/save", json={}).status_code == 409
    assert client.post("/api/render/optix-profile/reload", json={}).status_code == 409


def test_post_apply_missing_body_422(rig) -> None:
    """缺 profile 字段 → pydantic 422。"""
    assert rig.client().post("/api/render/optix-profile", json={}).status_code == 422


# ---------- 服务层：切换语义 ----------


def test_apply_prepare_failure_keeps_old_renderer() -> None:
    """候选 prepare 失败：原错抛出、候选被 close、旧 renderer 继续服务且 active
    不变（失败保留旧档不降级，ADR 0025 决策 8）。"""

    def failing_factory(profile: str) -> RecordingRenderer:
        return RecordingRenderer(profile, fail_prepare=True)

    rig = _Rig(factory_override=failing_factory)
    with pytest.raises(RuntimeError, match="后端故障"):
        rig.service.apply("balanced")
    assert rig.initial.close_calls == 0  # 旧档原样保留
    assert rig.service.view().active == "full_resolution"
    assert rig.capture.render().shape[:2] == (2048, 3072)  # 旧 renderer 仍可出图


def test_save_writes_active_profile_and_view_rereads_config(rig) -> None:
    """save 只写当前 active（apply 后的运行态档）；视图 saved 以重读文件为准。"""
    rig.service.apply("balanced")
    view = rig.service.save()
    assert rig.saved_profiles == ["balanced"]
    assert view.saved == "quality"  # load_config 替身真值（写入不改变本测试的读返回）


def test_reload_switches_to_file_profile_via_same_path(rig) -> None:
    """reload = 读文件档 + 与 apply 完全相同的切换路径（factory/replace 都走）。"""
    rig.service.apply("balanced")
    view = rig.service.reload()
    assert rig.factory_profiles == ["balanced", "quality"]  # apply 一段 + reload 一段
    assert view.active == "quality" == view.saved


def test_concurrent_switch_rejected_while_one_in_flight() -> None:
    """切档任务在途时第二个 apply/save 拒绝（不并行创建多个 CUDA context）。"""
    started = threading.Event()
    release = threading.Event()

    def blocking_factory(profile: str) -> RecordingRenderer:
        started.set()
        release.wait(timeout=5.0)
        return RecordingRenderer(profile)

    rig = _Rig(factory_override=blocking_factory)
    first = threading.Thread(target=rig.service.apply, args=("balanced",))
    first.start()
    assert started.wait(timeout=5.0)
    with pytest.raises(SimulatorError, match="切换进行中"):
        rig.service.apply("quality")
    with pytest.raises(SimulatorError, match="切换进行中"):
        rig.service.save()
    assert rig.service.view().switching is True  # 在途状态对 GET 可见
    release.set()
    first.join(timeout=5.0)
    assert rig.service.view().switching is False
    assert rig.service.view().active == "balanced"


def test_apply_unknown_profile_raises_service_error(rig) -> None:
    """服务层直接调用防线：未知档（含旧名 reference）SimulatorError。"""
    for bad in ("turbo", "reference"):
        with pytest.raises(SimulatorError, match="未知 OptiX 渲染档"):
            rig.service.apply(bad)


def test_apply_before_capture_bound_is_rejected() -> None:
    """CAPTURE 尚未装配（provider 返回 None）→ 操作拒绝（启动窗口不半切）；视图
    available 只看后端身份（selection 已知 optix 即 True），就绪缺口在操作时拦。"""
    service = OptixProfileService(lambda: None, lambda: RendererSelection("optix", FakeJpegRenderer(), "quality"))
    assert service.view().available is True
    assert service.view().active == "quality"
    with pytest.raises(SimulatorError, match="CAPTURE 出图服务未就绪"):
        service.apply("balanced")


# ---------- CaptureService.replace_renderer 竞态（#961 生命周期铁律） ----------


def test_replace_after_capture_close_rejects_and_closes_candidate(rig) -> None:
    """close 与 replace 竞争：close 先落地 → 候选被 close、旧 renderer 不双关、
    服务保持关闭（不复活）。"""
    rig.capture.close()
    assert rig.initial.close_calls == 1  # close 关的是当前 renderer
    candidate = RecordingRenderer("balanced")
    with pytest.raises(SimulatorError, match="已关闭"):
        rig.capture.replace_renderer(candidate)
    assert candidate.close_calls == 1  # 候选不泄漏
    assert rig.initial.close_calls == 1  # 旧 renderer 不被二次关闭
    with pytest.raises(SimulatorError, match="已关闭"):
        rig.capture.render()  # close 后不复活


def test_capture_close_is_idempotent(rig) -> None:
    """close 幂等：二次 close 直接返回（renderer 只关一次）。"""
    rig.capture.close()
    rig.capture.close()
    assert rig.initial.close_calls == 1


def test_prepare_failure_closes_candidate_and_keeps_old(rig) -> None:
    """prepare 失败：候选 close、原错抛出、旧 renderer 仍是服务 renderer。"""
    candidate = RecordingRenderer("balanced", fail_prepare=True)
    with pytest.raises(RuntimeError, match="后端故障"):
        rig.capture.replace_renderer(candidate)
    assert candidate.close_calls == 1
    assert rig.capture.render().shape[:2] == (2048, 3072)
    assert rig.initial.close_calls == 0


def test_replaced_old_renderer_receives_no_frames_after_swap() -> None:
    """换入后旧实例立即停服：render 只到新 renderer（帧边界原子性）。"""
    rig = _Rig()
    new = RecordingRenderer("balanced")
    rig.capture.replace_renderer(new)
    rig.capture.render()
    assert rig.initial.close_calls == 1
    assert len(new.snapshots) == 2  # prepare 一帧 + render 一帧
    assert len(rig.initial.snapshots) == 1  # 只有 _Rig 构造时的首帧


# ---------- SceneRenderer 类型防线（RendererSelection 身份字段） ----------


def test_webgl_selection_has_no_profile_identity(webgl_rig) -> None:
    """WebGL 选择结果的 profile 恒 None（raster/pathtrace 身份不伪装成 OptiX 档）。"""
    assert webgl_rig.selection.profile is None


def test_renderer_selection_is_frozen(rig) -> None:
    """冻结值对象：字段不可变（身份不被中途篡改）。"""
    with pytest.raises(FrozenInstanceError):
        rig.selection.profile = "balanced"  # type: ignore[misc]
