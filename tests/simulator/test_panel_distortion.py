# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板镜头畸变端点测试（#795；#923 状态收口改造；#1412 写回目标迁移）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/camera/distortion +
save/reload——当前系数与切换都读写共享 `RenderState` 唯一运行态（CAPTURE 与
面板预览两个出图链路消费同一状态，#923；RenderState 恒持有系数值，旧「无畸变
能力渲染器各键 null/保存 409」分支已删）、保存经 `ProfileStore.merge_into_active`
把五系数合并写入**激活渲染档案**（#1412：写回目标自 simulator.yaml 迁移至档案，
其余节保留）、重置从激活档案重读、非法 body（缺字段/非数值 422）。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；真实 WebGL 出图的畸变
warp 语义（GLSL 与 project_camera 对拍）由 tests/simulator/render/webgl/ 锁定
（skipif）。

档案根经 create_panel_app 的 profile_store 参数注入 tmp_path（测试不写真实
data/sim_profiles/，端点直接消费 ctx.profile_store）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.store.profile_store import DEFAULT_PROFILE_NAME, ProfileStore, default_profile
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig(tmp_path):
    """面板 + 共享渲染状态（默认全零系数）+ 生产出图服务 + tmp 激活档案根。

    返回 (render_state, TestClient)。
    """
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    return state, TestClient(app)


# ---------- GET 当前系数 ----------


def test_get_distortion_returns_zero_by_default(rig) -> None:
    """GET /api/camera/distortion 返回当前五系数（默认全零 = 无畸变，yaml 缺省口径）。"""
    _state, client = rig
    assert client.get("/api/camera/distortion").json() == {"k1": 0.0, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}


# ---------- POST 实时调参（写共享 RenderState） ----------


def test_post_distortion_writes_shared_render_state(rig) -> None:
    """POST 五系数全量 → 写共享 RenderState（CAPTURE 与面板预览两个出图链路同一
    状态源，下次出图经快照载荷全量直传），GET 跟随。

    系数次序 = OpenCV 惯例 (k1,k2,p1,p2,k3)——故意给 p1/p2 与 k3 不同值锁次序
    （次序错位本测试必红）。
    """
    state, client = rig
    body = {"k1": -0.2, "k2": 0.05, "p1": 0.001, "p2": -0.002, "k3": 0.01}
    response = client.post("/api/camera/distortion", json=body)
    assert response.status_code == 200
    assert response.json() == body
    assert state.view().distortion == (-0.2, 0.05, 0.001, -0.002, 0.01)
    assert client.get("/api/camera/distortion").json() == body


def test_post_distortion_missing_field_422(rig) -> None:
    """缺字段（五系数非全量）→ pydantic 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/distortion", json={"k1": 0.1}).status_code == 422
    assert state.view().distortion == (0.0, 0.0, 0.0, 0.0, 0.0)


def test_post_distortion_non_numeric_422(rig) -> None:
    """系数非数值（字符串）→ pydantic 422。"""
    _state, client = rig
    body = {"k1": "big", "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    assert client.post("/api/camera/distortion", json=body).status_code == 422


# ---------- 保存写回激活档案 / 重置（tmp 档案根） ----------


def test_save_distortion_writes_active_profile_and_reload_restores(rig, tmp_path) -> None:
    """保存：当前运行态系数写入激活档案（畸变节覆盖）；重置：从激活档案重读重置
    运行态（改运行态 → 保存 → 再改 → 重置 → 回到保存值）。写回目标不再是
    simulator.yaml（#1412）：tmp 根不产出 yaml 文件。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    body = {"k1": -0.15, "k2": 0.03, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    client.post("/api/camera/distortion", json=body)
    # 保存前档案不变（调参不自动落盘，#469 定案）
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["distortion"]["k1"] == 0.0
    assert client.post("/api/camera/distortion/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["distortion"] == {"k1": -0.15, "k2": 0.03, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert not (tmp_path / "simulator.yaml").exists()  # 写回目标不再是 yaml
    # 改运行态 → 重置 → 回保存值
    client.post("/api/camera/distortion", json={"k1": 0.5, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0})
    assert client.post("/api/camera/distortion/reload").status_code == 200
    assert state.view().distortion == (-0.15, 0.03, 0.0, 0.0, 0.0)


def test_save_distortion_preserves_other_profile_sections(rig, tmp_path) -> None:
    """保存只覆盖畸变节（ProfileStore.merge_into_active 读-改-写）：档案线宽/材质/预留节原值保留。"""
    from dataclasses import replace

    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    custom = replace(
        default_profile(),
        tray_print={"ring_line_width": 0.00035},
        materials={"table": "white_paper", "tray_board": "tray_default"},
        blocks={"red": {"height": 0.03}},
    )
    store.save(DEFAULT_PROFILE_NAME, custom)
    client.post("/api/camera/distortion", json={"k1": 0.1, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0})
    assert client.post("/api/camera/distortion/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.1)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}


def test_save_distortion_without_active_pointer_creates_default(rig, tmp_path) -> None:
    """档案根无指针无档案：保存自动补 default（激活指针就位），载入后指针指向 default。"""
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    client.post("/api/camera/distortion", json={"k1": 0.2, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0})
    assert client.post("/api/camera/distortion/save").status_code == 200
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["distortion"]["k1"] == pytest.approx(0.2)


def test_reload_defaults_to_zero_profile(tmp_path) -> None:
    """重置：激活档案（默认档）全零 → 运行态回到全零。"""
    world = default_world(seed=42)
    state = make_render_state(distortion=(0.1, 0.0, 0.0, 0.0, 0.0))
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    assert client.post("/api/camera/distortion/reload").status_code == 200
    assert state.view().distortion == (0.0, 0.0, 0.0, 0.0, 0.0)
