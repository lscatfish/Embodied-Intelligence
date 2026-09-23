# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板相机视场角端点测试（#1413：物理变焦语义，与畸变同构链路）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/camera/fov + save/reload——
读写共享 `RenderState` 唯一运行态（CAPTURE 与面板预览两个出图链路消费同一状态，
#923；下一帧快照 CameraFrame.fx/fy 按 FOV 重算直传，WebGL/OptiX 双端零改动），
保存经 `ProfileStore.merge_into_active` 把当前视场角合并写入**激活渲染档案**
camera 节（焦距不进 simulator.yaml，#1409；其余节保留）、重置从激活档案重读、
越界（40~80° 外）/非法 body（缺字段/非数值）422。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；快照内参随 FOV 重算的
数学由 tests/simulator/test_renderer.py 锁定。

档案根经 create_panel_app 的 profile_store 参数注入 tmp_path（测试不写真实
data/sim_profiles/，端点直接消费 ctx.profile_store）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.config.mount import DEFAULT_CAMERA_FOV_DEG
from simulator.store.profile_store import DEFAULT_PROFILE_NAME, ProfileStore, default_profile
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig(tmp_path):
    """面板 + 共享渲染状态（默认视场角 = 实机实测口径，#1904）+ 生产出图服务 + tmp 激活档案根。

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


# ---------- GET 当前视场角 ----------


def test_get_camera_fov_returns_default(rig) -> None:
    """GET /api/camera/fov 返回当前视场角（默认 = DEFAULT_CAMERA_FOV_DEG 实机口径，与相机构造期内参口径一致）。"""
    _state, client = rig
    assert client.get("/api/camera/fov").json() == {"horizontal_fov_deg": pytest.approx(DEFAULT_CAMERA_FOV_DEG)}


# ---------- POST 实时调参（写共享 RenderState） ----------


def test_post_camera_fov_writes_shared_render_state(rig) -> None:
    """POST 视场角 → 写共享 RenderState（下一次快照 fx/fy 按新 FOV 重算），GET 跟随。"""
    state, client = rig
    response = client.post("/api/camera/fov", json={"horizontal_fov_deg": 45.0})
    assert response.status_code == 200
    assert response.json() == {"horizontal_fov_deg": pytest.approx(45.0)}
    assert state.view().camera_fov_deg == pytest.approx(45.0)


def test_post_camera_fov_out_of_range_422(rig) -> None:
    """越界（40~80° 可调范围外）→ 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/fov", json={"horizontal_fov_deg": 39.9}).status_code == 422
    assert client.post("/api/camera/fov", json={"horizontal_fov_deg": 80.1}).status_code == 422
    assert state.view().camera_fov_deg == pytest.approx(DEFAULT_CAMERA_FOV_DEG)


def test_post_camera_fov_non_numeric_422(rig) -> None:
    """视场角非数值（字符串）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/camera/fov", json={"horizontal_fov_deg": "wide"}).status_code == 422


def test_post_camera_fov_missing_field_422(rig) -> None:
    """缺字段 → pydantic 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/camera/fov", json={}).status_code == 422
    assert state.view().camera_fov_deg == pytest.approx(DEFAULT_CAMERA_FOV_DEG)


# ---------- 保存写回激活档案 / 重置（tmp 档案根） ----------


def test_save_camera_fov_writes_active_profile_and_reload_restores(rig, tmp_path) -> None:
    """保存：当前运行态视场角写入激活档案 camera 节；重置：从激活档案重读重置
    运行态（改运行态 → 保存 → 再改 → 重置 → 回到保存值）。焦距不进
    simulator.yaml（#1409）：tmp 根不产出 yaml 文件。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 50.0})
    # 保存前档案不变（调参不自动落盘，#469 定案）
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["horizontal_fov_deg"] == pytest.approx(DEFAULT_CAMERA_FOV_DEG)
    assert client.post("/api/camera/fov/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(50.0)
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert not (tmp_path / "simulator.yaml").exists()  # 焦距不进 simulator.yaml
    # 改运行态 → 重置 → 回保存值
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 70.0})
    assert client.post("/api/camera/fov/reload").status_code == 200
    assert state.view().camera_fov_deg == pytest.approx(50.0)


def test_save_camera_fov_preserves_other_profile_sections(rig, tmp_path) -> None:
    """保存只覆盖视场角键（ProfileStore.merge_into_active 读-改-写）：档案畸变/
    预留节/线宽/材质原值保留。"""
    from dataclasses import replace

    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    custom = replace(
        default_profile(),
        camera={
            "focal": {},
            "distortion": {"k1": 0.12, "k2": -0.03, "p1": 0.0, "p2": 0.0, "k3": 0.05},
            "exposure": 1.0,
            "grain": 0.012,
            "horizontal_fov_deg": 55.0,
        },
        tray_print={"ring_line_width": 0.00035},
        materials={"table": "white_paper", "tray_board": "tray_default"},
        blocks={"red": {"height": 0.03}},
    )
    store.save(DEFAULT_PROFILE_NAME, custom)
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 65.0})
    assert client.post("/api/camera/fov/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(65.0)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["focal"] == {} and profile.camera["exposure"] == pytest.approx(1.0)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}


def test_save_camera_fov_without_active_pointer_creates_default(rig, tmp_path) -> None:
    """档案根无指针无档案：保存自动补 default（激活指针就位），载入后指针指向 default。"""
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 48.0})
    assert client.post("/api/camera/fov/save").status_code == 200
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert store.load_data(DEFAULT_PROFILE_NAME).camera["horizontal_fov_deg"] == pytest.approx(48.0)


def test_reload_from_default_profile_restores_60(tmp_path) -> None:
    """重置：激活档案（默认档）→ 运行态回到默认视场角（改过运行态后重置还原）。"""
    world = default_world(seed=42)
    state = make_render_state(camera_fov_deg=70.0)
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    client = TestClient(app)
    assert client.post("/api/camera/fov/reload").status_code == 200
    assert state.view().camera_fov_deg == pytest.approx(DEFAULT_CAMERA_FOV_DEG)
