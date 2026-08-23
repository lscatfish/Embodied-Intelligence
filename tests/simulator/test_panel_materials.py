"""仿真 Web 面板表面材质端点测试（issue #742 / #752 PR-3）。

FastAPI TestClient 直测 create_panel_app：GET /api/materials（available 按档案
surface 字段归组——桌面只见桌面档/托盘只见托盘档，目录即唯一数据源；active 来自
渲染器实例属性）与 POST /api/materials/activate（对 CAPTURE 与面板预览两个渲染器
同步 set_materials；缺字段/非字符串/未知 surface/档案不属于该 surface（含跨组）
422）、视图载荷经 app 层附加 materials 字段（#457 scene_locked 先例）、档案目录
缺失 create_panel_app 抛 SimulatorError（入库目录缺失 = 仓库损坏，不兜底）。

渲染器用 render_testkit.MaterialsRecordingRenderer 替身（只伪造浏览器 I/O + 记录
材质切换），无浏览器环境可跑；真实 WebGL 出图应用材质的语义由
tests/simulator/render/webgl/ 锁定（skipif）。available 断言基于真实入库档案目录。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import FakeJpegRenderer, MaterialsRecordingRenderer

import simulator.web.app as app_module
from simulator.web.app import create_panel_app
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world

# 本 PR 入库档案按 surface 字段归组（available 断言基线；目录即唯一数据源，加档自动归组）
TABLE_PROFILES = ["painted_steel", "reflective", "white_paper"]
TRAY_PROFILES = ["tray_default"]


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
    （按档案 surface 字段归组——桌面 3 档不含托盘档、托盘 1 档，不硬编码清单）。"""
    panel_renderer, _capture, client = rig
    body = client.get("/api/materials").json()
    assert set(body["surfaces"]) == {"table", "tray_board"}
    assert body["surfaces"]["table"]["active"] == panel_renderer.materials["table"]
    assert body["surfaces"]["tray_board"]["active"] == "tray_default"
    # per-surface 归组：桌面只见桌面三档、托盘只见托盘一档（跨组不混入）
    assert body["surfaces"]["table"]["available"] == TABLE_PROFILES
    assert body["surfaces"]["tray_board"]["available"] == TRAY_PROFILES
    assert "tray_default" not in body["surfaces"]["table"]["available"]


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
    assert body["surface"] == "table"  # 归组字段随档案直出（schema 锁定）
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
    # 托盘唯一档 tray_default：幂等激活成功，双渲染器对齐（table 拉齐到面板基准）
    response = client.post(
        "/api/materials/activate", json={"surface": "tray_board", "material": "tray_default"}
    )
    assert response.status_code == 200
    assert panel_renderer.materials == {"table": "painted_steel", "tray_board": "tray_default"}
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
    """material 不在该 surface 归组的档案名内 → 422：不存在的档案 + 跨组档案
    （如把托盘档 tray_default 激活到桌面、把桌面档激活到托盘）都不放行。"""
    _panel, _capture, client = rig
    for bad in ("no_such_profile", ""):
        response = client.post(
            "/api/materials/activate", json={"surface": "table", "material": bad}
        )
        assert response.status_code == 422
    # 跨组档案（存在但不属于该 surface）
    assert (
        client.post("/api/materials/activate", json={"surface": "table", "material": "tray_default"}).status_code
        == 422
    )
    assert (
        client.post("/api/materials/activate", json={"surface": "tray_board", "material": "painted_steel"}).status_code
        == 422
    )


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


# ---------- 档案目录缺失（入库目录缺失 = 仓库损坏，不兜底） ----------


def test_create_panel_app_missing_materials_dir_raises(monkeypatch, tmp_path) -> None:
    """simulator_materials/ 目录缺失 → create_panel_app 构造即抛 SimulatorError
    （显式早于 StaticFiles 的 RuntimeError；可本地构造的错误路径必须锁定，不加 skip）。"""
    monkeypatch.setattr(app_module, "MATERIALS_DIR", tmp_path / "nope")
    world = default_world(seed=42)
    with pytest.raises(SimulatorError, match="材质档案目录缺失"):
        create_panel_app(world, FakeJpegRenderer())
