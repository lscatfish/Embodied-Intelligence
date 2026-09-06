# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板通光量端点测试（#1414：线性域曝光增益，与视场角同构链路）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/camera/exposure + save/reload——
读写共享 `RenderState` 唯一运行态（CAPTURE 与面板预览两个出图链路消费同一状态，
#923；下一帧快照 exposure 字段直传 WebGL tone map uniform 与 OptiX 后处理内核，
Neutral 曲线前乘、两链同一语义），保存经 `ProfileStore.merge_into_active` 把当前
通光量合并写入**激活渲染档案** camera 节（其余节保留；不做自动曝光模拟）、重置从
激活档案重读、越界（0.25~4.0 外）/非法 body（缺字段/非数值）422。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；曝光进入 tone map 的数学
由 tests/simulator/panel_js/tone_map.test.mjs（纯函数固定向量）与 GPU 层内语义
对拍（test_optix_gpu / test_pathtrace_renderer）锁定。

档案根经 create_panel_app 的 profile_store 参数注入 tmp_path（测试不写真实
data/sim_profiles/，端点直接消费 ctx.profile_store）。
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.store.profile_store import DEFAULT_PROFILE_NAME, ProfileStore, default_profile
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig(tmp_path):
    """面板 + 共享渲染状态（默认通光量 1.0）+ 生产出图服务 + tmp 激活档案根。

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


# ---------- GET 当前通光量 ----------


def test_get_exposure_returns_default(rig) -> None:
    """GET /api/camera/exposure 返回当前通光量（默认 1.0，与未接曝光链路逐位一致）。"""
    _state, client = rig
    assert client.get("/api/camera/exposure").json() == {"exposure": pytest.approx(1.0)}


# ---------- POST 实时调参（写共享 RenderState） ----------


def test_post_exposure_writes_shared_render_state(rig) -> None:
    """POST 通光量 → 写共享 RenderState（下一次快照 exposure 字段直传 tone map），
    GET 跟随。"""
    state, client = rig
    response = client.post("/api/camera/exposure", json={"exposure": 1.5})
    assert response.status_code == 200
    assert response.json() == {"exposure": pytest.approx(1.5)}
    assert state.view().exposure == pytest.approx(1.5)


def test_post_exposure_out_of_range_422(rig) -> None:
    """越界（0.25~4.0 可调范围外）→ 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/exposure", json={"exposure": 0.24}).status_code == 422
    assert client.post("/api/camera/exposure", json={"exposure": 4.1}).status_code == 422
    assert state.view().exposure == pytest.approx(1.0)


def test_post_exposure_non_numeric_422(rig) -> None:
    """通光量非数值（字符串）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/camera/exposure", json={"exposure": "bright"}).status_code == 422


def test_post_exposure_missing_field_422(rig) -> None:
    """缺字段 → pydantic 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/exposure", json={}).status_code == 422
    assert state.view().exposure == pytest.approx(1.0)


# ---------- 保存写回激活档案 / 重置（tmp 档案根） ----------


def test_save_exposure_writes_active_profile_and_reload_restores(rig, tmp_path) -> None:
    """保存：当前运行态通光量写入激活档案 camera 节；重置：从激活档案重读重置
    运行态（改运行态 → 保存 → 再改 → 重置 → 回到保存值）。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    client.post("/api/camera/exposure", json={"exposure": 2.5})
    # 保存前档案不变（调参不自动落盘，#469 定案）
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["exposure"] == pytest.approx(1.0)
    assert client.post("/api/camera/exposure/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["exposure"] == pytest.approx(2.5)
    assert store.read_active() == DEFAULT_PROFILE_NAME
    # 改运行态 → 重置 → 回保存值
    client.post("/api/camera/exposure", json={"exposure": 0.5})
    assert client.post("/api/camera/exposure/reload").status_code == 200
    assert state.view().exposure == pytest.approx(2.5)


def test_save_exposure_preserves_other_profile_sections(rig, tmp_path) -> None:
    """保存只覆盖通光量键（ProfileStore.merge_into_active 读-改-写）：档案畸变/
    fov/预留节/线宽/材质原值保留。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    custom = replace(
        default_profile(),
        camera={
            "focal": {},
            "distortion": {"k1": 0.12, "k2": -0.03, "p1": 0.0, "p2": 0.0, "k3": 0.05},
            "exposure": 1.5,
            "grain": 0.02,
            "horizontal_fov_deg": 55.0,
        },
        tray_print={"ring_line_width": 0.00035},
        materials={"table": "white_paper", "tray_board": "tray_default"},
        blocks={"red": {"height": 0.03}},
    )
    store.save(DEFAULT_PROFILE_NAME, custom)
    client.post("/api/camera/exposure", json={"exposure": 3.0})
    assert client.post("/api/camera/exposure/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["exposure"] == pytest.approx(3.0)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(55.0)
    assert profile.camera["focal"] == {}
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}


def test_save_exposure_without_active_pointer_creates_default(rig, tmp_path) -> None:
    """档案根无指针无档案：保存自动补 default（激活指针就位），载入后指针指向 default。"""
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    client.post("/api/camera/exposure", json={"exposure": 1.8})
    assert client.post("/api/camera/exposure/save").status_code == 200
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["exposure"] == pytest.approx(1.8)


def test_reload_from_default_profile_restores_1(tmp_path) -> None:
    """重置：激活档案（默认档）1.0 → 运行态回到 1.0（改过运行态后重置还原）。"""
    world = default_world(seed=42)
    state = make_render_state(exposure=2.0)
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    assert client.post("/api/camera/exposure/reload").status_code == 200
    assert state.view().exposure == pytest.approx(1.0)
