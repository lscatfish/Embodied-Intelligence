"""仿真 Web 面板表面材质端点测试（issue #742 / #752 PR-3）。

FastAPI TestClient 直测 create_panel_app：GET /api/materials（available 扫描仓库
simulator_materials/ 档案目录、active 来自渲染器实例属性）与 POST
/api/materials/activate（对 CAPTURE 与面板预览两个渲染器同步 set_materials；
缺字段/非字符串/未知 surface/档案不在目录内 422）、视图载荷经 app 层附加
materials 字段（#457 scene_locked 先例）。

渲染器用 render_testkit.MaterialsRecordingRenderer 替身（只伪造浏览器 I/O + 记录
材质切换），无浏览器环境可跑；真实 WebGL 出图应用材质的语义由
tests/simulator/render/webgl/ 锁定（skipif）。available 断言基于真实入库档案目录
（目录即唯一数据源，四档随本 PR 入库）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import FakeJpegRenderer, MaterialsRecordingRenderer

from simulator.web.app import create_panel_app
from simulator.world.layout import default_world

# 本 PR 入库的四档材质档案（available 断言基线；目录即唯一数据源，加档自动可见）
KNOWN_PROFILES = ["painted_steel", "reflective", "tray_default", "white_paper"]


@pytest.fixture
def rig():
    """面板 + 两个材质替身渲染器（panel 预览默认档、CAPTURE 白纸档，独立初始值）。

    返回 (panel_renderer, capture_renderer, TestClient)——断言两个渲染器的切换同步。
    """
    world = default_world(seed=42)
    panel_renderer = MaterialsRecordingRenderer(
        width=768, height=512, materials={"table": "painted_steel", "tray_board": "tray_default"}
    )
    capture_renderer = MaterialsRecordingRenderer(
        materials={"table": "white_paper", "tray_board": "tray_default"}
    )
    app = create_panel_app(world, panel_renderer, capture_renderer=capture_renderer)
    return panel_renderer, capture_renderer, TestClient(app)


# ---------- GET 材质清单 ----------


def test_get_materials_lists_surfaces(rig) -> None:
    """GET /api/materials：两 surface 各给 active（渲染器实例属性）与 available
    （扫描档案目录，含本 PR 入库四档，不硬编码清单）。"""
    panel_renderer, _capture, client = rig
    body = client.get("/api/materials").json()
    assert set(body["surfaces"]) == {"table", "tray_board"}
    assert body["surfaces"]["table"]["active"] == panel_renderer.materials["table"]
    assert body["surfaces"]["tray_board"]["active"] == "tray_default"
    assert set(body["surfaces"]["table"]["available"]) == set(KNOWN_PROFILES)
    # 档案 schema 无 surface 归属字段——各 surface 可用集合同为全目录
    assert body["surfaces"]["table"]["available"] == body["surfaces"]["tray_board"]["available"]


def test_get_materials_active_none_for_renderer_without_materials() -> None:
    """无材质能力的渲染器（如 FakeJpegRenderer 默认）→ active 为 None（不抛错）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, FakeJpegRenderer()))
    body = client.get("/api/materials").json()
    assert body["surfaces"]["table"]["active"] is None


def test_static_materials_route_serves_profiles(rig) -> None:
    """静态路由 /materials/<名>.json 供出图页 fetch 档案（JS 消费的唯一通道）。"""
    _panel, _capture, client = rig
    response = client.get("/materials/painted_steel.json")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "painted_steel"
    assert {"baseColor", "metalness", "roughness", "clearcoat", "clearcoatRoughness"} <= set(body)


# ---------- POST 激活 ----------


def test_post_materials_activate_switches_both_renderers(rig) -> None:
    """POST 激活对 CAPTURE 与面板预览两个渲染器同步 set_materials，GET 跟随。"""
    panel_renderer, capture_renderer, client = rig
    response = client.post(
        "/api/materials/activate", json={"surface": "table", "material": "reflective"}
    )
    assert response.status_code == 200
    assert response.json()["materials"] == {"table": "reflective", "tray_board": "tray_default"}
    # 两个渲染器都已切换（断言公开 materials 属性，不走私有）
    assert panel_renderer.materials == {"table": "reflective", "tray_board": "tray_default"}
    assert capture_renderer.materials == {"table": "reflective", "tray_board": "tray_default"}
    assert client.get("/api/materials").json()["surfaces"]["table"]["active"] == "reflective"


def test_post_materials_activate_tray_board(rig) -> None:
    """tray_board surface 同一激活机制（面板暂不出下拉，API 能力留位）。

    同步语义镜像 set_lighting：POST 后两渲染器映射完全一致（以面板渲染器当前映射
    为基准更新该 surface）——生产两渲染器同初值（runner 同一 load_materials），
    激活后必然一致；本测试初始值故意不同，断言「对齐」而非「各自保留」。
    """
    panel_renderer, capture_renderer, client = rig
    response = client.post(
        "/api/materials/activate", json={"surface": "tray_board", "material": "painted_steel"}
    )
    assert response.status_code == 200
    assert capture_renderer.materials["tray_board"] == "painted_steel"
    # 两渲染器映射对齐（面板渲染器基准：table=painted_steel + tray_board=painted_steel）
    assert panel_renderer.materials == {"table": "painted_steel", "tray_board": "painted_steel"}
    assert capture_renderer.materials == panel_renderer.materials


def test_post_materials_without_capture_renderer_switches_panel_only() -> None:
    """未注入 capture_renderer 时只切面板渲染器（单渲染器测试/既有调用零改动）。"""
    world = default_world(seed=42)
    panel_renderer = MaterialsRecordingRenderer(materials={"table": "painted_steel", "tray_board": "tray_default"})
    client = TestClient(create_panel_app(world, panel_renderer))
    response = client.post(
        "/api/materials/activate", json={"surface": "table", "material": "white_paper"}
    )
    assert response.status_code == 200
    assert panel_renderer.materials["table"] == "white_paper"


# ---------- 非法 body（缺字段/非字符串/未知 surface/档案不存在 → 422） ----------


def test_post_materials_missing_field_422(rig) -> None:
    """缺 surface / material 字段 → pydantic 422。"""
    _panel, _capture, client = rig
    assert client.post("/api/materials/activate", json={}).status_code == 422
    assert client.post("/api/materials/activate", json={"surface": "table"}).status_code == 422
    assert (
        client.post("/api/materials/activate", json={"material": "white_paper"}).status_code == 422
    )


def test_post_materials_non_string_422(rig) -> None:
    """surface / material 非字符串（数字）→ pydantic 422。"""
    _panel, _capture, client = rig
    assert (
        client.post("/api/materials/activate", json={"surface": 1, "material": "white_paper"}).status_code
        == 422
    )
    assert (
        client.post("/api/materials/activate", json={"surface": "table", "material": 2}).status_code
        == 422
    )


def test_post_materials_unknown_surface_422(rig) -> None:
    """surface 不在白名单（table/tray_board）→ 422（服务端单一来源 mount.MATERIAL_SURFACES）。"""
    _panel, capture_renderer, client = rig
    response = client.post(
        "/api/materials/activate", json={"surface": "slot", "material": "painted_steel"}
    )
    assert response.status_code == 422
    # 非法请求不改变渲染器状态
    assert capture_renderer.materials == {"table": "white_paper", "tray_board": "tray_default"}


def test_post_materials_unknown_profile_422(rig) -> None:
    """material 不是档案目录内的档案名 → 422（目录即唯一数据源）。"""
    _panel, _capture, client = rig
    for bad in ("no_such_profile", ""):
        response = client.post(
            "/api/materials/activate", json={"surface": "table", "material": bad}
        )
        assert response.status_code == 422


# ---------- 视图载荷附加 materials（#457 scene_locked 先例） ----------


def test_panel_view_carries_materials_and_follows_switch(rig) -> None:
    """GET /api/panel/view 附加 materials 字段（app 层附加，值 = 渲染器实例属性）；
    POST 激活后视图载荷跟随。"""
    _panel, _capture, client = rig
    assert client.get("/api/panel/view").json()["materials"] == {
        "table": "painted_steel",
        "tray_board": "tray_default",
    }
    client.post("/api/materials/activate", json={"surface": "table", "material": "reflective"})
    assert client.get("/api/panel/view").json()["materials"]["table"] == "reflective"
