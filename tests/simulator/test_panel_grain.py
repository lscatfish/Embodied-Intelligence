# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板出图颗粒端点测试（#1419：线性域均匀亮度噪声 ±，与通光量同构链路）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/camera/grain + save/reload——
读写共享 `RenderState` 唯一运行态（CAPTURE 与面板预览两个出图链路消费同一状态，
#923；下一帧快照 grain 字段直传 WebGL finish pass uniform 与 OptiX 后处理内核，
tone map 后线性域同点加噪、两链同一语义），保存经 `ProfileStore.merge_into_active`
把当前颗粒幅度合并写入**激活渲染档案** camera 节（其余节保留）、重置从激活档案
重读、越界（0.0~0.05 外）/非法 body（缺字段/非数值）422。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；颗粒进入 finish pass 的
数学由 tests/simulator/panel_js/post.test.mjs（uniform 参数化）与 GPU 层内语义
对拍（test_optix_gpu / test_pathtrace_renderer 块方差锚）锁定。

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
    """面板 + 共享渲染状态（默认颗粒 0.012）+ 生产出图服务 + tmp 激活档案根。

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


# ---------- GET 当前出图颗粒 ----------


def test_get_grain_returns_default(rig) -> None:
    """GET /api/camera/grain 返回当前颗粒幅度（默认 0.012，对齐真机实测）。"""
    _state, client = rig
    assert client.get("/api/camera/grain").json() == {"grain": pytest.approx(0.012)}


# ---------- POST 实时调参（写共享 RenderState） ----------


def test_post_grain_writes_shared_render_state(rig) -> None:
    """POST 颗粒 → 写共享 RenderState（下一次快照 grain 字段直传 finish pass），
    GET 跟随。0 = 关闭颗粒（像素级直通红线，量程内合法值）。"""
    state, client = rig
    response = client.post("/api/camera/grain", json={"grain": 0.02})
    assert response.status_code == 200
    assert response.json() == {"grain": pytest.approx(0.02)}
    assert state.view().grain == pytest.approx(0.02)
    response = client.post("/api/camera/grain", json={"grain": 0.0})
    assert response.status_code == 200
    assert state.view().grain == pytest.approx(0.0)


def test_post_grain_out_of_range_422(rig) -> None:
    """越界（0.0~0.05 可调范围外）→ 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/grain", json={"grain": -0.001}).status_code == 422
    assert client.post("/api/camera/grain", json={"grain": 0.051}).status_code == 422
    assert state.view().grain == pytest.approx(0.012)


def test_post_grain_non_numeric_422(rig) -> None:
    """颗粒非数值（字符串）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/camera/grain", json={"grain": "noisy"}).status_code == 422


def test_post_grain_missing_field_422(rig) -> None:
    """缺字段 → pydantic 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/grain", json={}).status_code == 422
    assert state.view().grain == pytest.approx(0.012)


# ---------- 保存写回激活档案 / 重置（tmp 档案根） ----------


def test_save_grain_writes_active_profile_and_reload_restores(rig, tmp_path) -> None:
    """保存：当前运行态颗粒写入激活档案 camera 节；重置：从激活档案重读重置
    运行态（改运行态 → 保存 → 再改 → 重置 → 回到保存值）。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    client.post("/api/camera/grain", json={"grain": 0.025})
    # 保存前档案不变（调参不自动落盘，#469 定案）
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["grain"] == pytest.approx(0.012)
    assert client.post("/api/camera/grain/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["grain"] == pytest.approx(0.025)
    assert store.read_active() == DEFAULT_PROFILE_NAME
    # 改运行态 → 重置 → 回保存值
    client.post("/api/camera/grain", json={"grain": 0.005})
    assert client.post("/api/camera/grain/reload").status_code == 200
    assert state.view().grain == pytest.approx(0.025)


def test_save_grain_preserves_other_profile_sections(rig, tmp_path) -> None:
    """保存只覆盖颗粒键（ProfileStore.merge_into_active 读-改-写）：档案畸变/
    fov/通光量/预留节/线宽/材质原值保留。"""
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
    client.post("/api/camera/grain", json={"grain": 0.03})
    assert client.post("/api/camera/grain/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["grain"] == pytest.approx(0.03)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["exposure"] == pytest.approx(1.5)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(55.0)
    assert profile.camera["focal"] == {}
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}


def test_save_grain_without_active_pointer_creates_default(rig, tmp_path) -> None:
    """档案根无指针无档案：保存自动补 default（激活指针就位），载入后指针指向 default。"""
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    client.post("/api/camera/grain", json={"grain": 0.018})
    assert client.post("/api/camera/grain/save").status_code == 200
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["grain"] == pytest.approx(0.018)


def test_reload_from_default_profile_restores_measured_default(tmp_path) -> None:
    """重置：激活档案（默认档）0.012 → 运行态回到 0.012（改过运行态后重置还原）。"""
    world = default_world(seed=42)
    state = make_render_state(grain=0.02)
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    assert client.post("/api/camera/grain/reload").status_code == 200
    assert state.view().grain == pytest.approx(0.012)
