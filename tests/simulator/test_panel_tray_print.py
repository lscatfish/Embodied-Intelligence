# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板托盘框线线宽端点测试（#1350；#1412 写回目标迁移）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/tray-print/line-width +
save/reload——读写共享 `RenderState` 唯一运行态（CAPTURE 与面板预览两个出图链路
消费同一状态，与畸变同模式，#923），保存经 `ProfileStore.merge_into_active`
把当前线宽合并写入**激活渲染档案**（#1412：写回目标自 simulator.yaml 迁移至档案，
其余节保留）、重置从激活档案重读、越界（0.1~0.6mm 外）/非法 body（缺字段/非数值）422。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；双端渲染语义由
tests/simulator/render/optix/test_params.py（几何镜像）与
tests/simulator/render/webgl/（契约，skipif）锁定。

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
    """面板 + 共享渲染状态（默认线宽 0.2mm）+ 生产出图服务 + tmp 激活档案根。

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


# ---------- GET 当前线宽 ----------


def test_get_line_width_returns_default(rig) -> None:
    """GET /api/tray-print/line-width 返回当前线宽（默认 0.2mm，yaml 缺省口径）。"""
    _state, client = rig
    assert client.get("/api/tray-print/line-width").json() == {"ring_line_width": pytest.approx(0.0002)}


# ---------- POST 实时调参（写共享 RenderState） ----------


def test_post_line_width_writes_shared_render_state(rig) -> None:
    """POST 线宽 → 写共享 RenderState（下次出图经快照载荷下发），GET 跟随。"""
    state, client = rig
    response = client.post("/api/tray-print/line-width", json={"ring_line_width": 0.00035})
    assert response.status_code == 200
    assert response.json() == {"ring_line_width": pytest.approx(0.00035)}
    assert state.view().tray_line_width == pytest.approx(0.00035)


def test_post_line_width_out_of_range_422(rig) -> None:
    """越界（0.1~0.6mm 可调范围外）→ 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/tray-print/line-width", json={"ring_line_width": 0.00005}).status_code == 422
    assert client.post("/api/tray-print/line-width", json={"ring_line_width": 0.001}).status_code == 422
    assert state.view().tray_line_width == pytest.approx(0.0002)


def test_post_line_width_non_numeric_422(rig) -> None:
    """线宽非数值（字符串）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/tray-print/line-width", json={"ring_line_width": "thin"}).status_code == 422


def test_post_line_width_missing_field_422(rig) -> None:
    """缺字段 → pydantic 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/tray-print/line-width", json={}).status_code == 422
    assert state.view().tray_line_width == pytest.approx(0.0002)


# ---------- 保存写回激活档案 / 重置（tmp 档案根） ----------


def test_save_line_width_writes_active_profile_and_reload_restores(rig, tmp_path) -> None:
    """保存：当前运行态线宽写入激活档案；重置：从激活档案重读重置运行态（改运行态
    → 保存 → 再改 → 重置 → 回到保存值）。写回目标不再是 simulator.yaml（#1412）：
    tmp 根不产出 yaml 文件。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    state, client = rig
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0003})
    # 保存前档案不变（调参不自动落盘，#469 定案）
    assert store.load_data(DEFAULT_PROFILE_NAME).tray_print["ring_line_width"] == pytest.approx(0.0002)
    assert client.post("/api/tray-print/line-width/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0003)
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert not (tmp_path / "simulator.yaml").exists()  # 写回目标不再是 yaml
    # 改运行态 → 重置 → 回保存值
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0005})
    assert client.post("/api/tray-print/line-width/reload").status_code == 200
    assert state.view().tray_line_width == pytest.approx(0.0003)


def test_save_line_width_preserves_other_profile_sections(rig, tmp_path) -> None:
    """保存只覆盖线宽节（ProfileStore.merge_into_active 读-改-写）：档案畸变/材质/预留节原值保留。"""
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
            "horizontal_fov_deg": 65.0,
        },
        materials={"table": "white_paper", "tray_board": "tray_default"},
        blocks={"red": {"height": 0.03}},
    )
    store.save(DEFAULT_PROFILE_NAME, custom)
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0004})
    assert client.post("/api/tray-print/line-width/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["distortion"] == {
        "k1": pytest.approx(0.12),
        "k2": pytest.approx(-0.03),
        "p1": 0.0,
        "p2": 0.0,
        "k3": pytest.approx(0.05),
    }
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(65.0)  # 未被线宽合并覆盖
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0004)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}
