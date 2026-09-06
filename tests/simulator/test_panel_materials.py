# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板表面材质端点测试（issue #742 / #752 PR-3；#923 状态收口改造）。

FastAPI TestClient 直测 create_panel_app：GET /api/materials（available 按档案
surface 字段归组——桌面只见桌面档/托盘只见托盘档，MaterialCatalog 唯一扫描源；
active 来自 RenderState 运行态；profiles 携带完整档案供前端 label 与
applyMaterials 消费，#923）与 POST /api/materials/activate（写共享 RenderState，
档案不存在/归属错配（含跨组）由 MaterialCatalog 单一校验源 422）、视图载荷经
app 层附加 materials 字段（{surface: 完整档案}，#457 scene_locked 先例）、档案
目录缺失 create_panel_app 抛 SimulatorError（入库目录缺失 = 仓库损坏，不兜底）。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；真实 WebGL 出图应用材质的
语义由 tests/simulator/render/webgl/ 锁定（skipif）。available 断言基于真实入库
档案目录。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

import simulator.web.app as app_module
from simulator.web.app import create_panel_app
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world

# 本 PR 入库档案按 surface 字段归组（available 断言基线；目录即唯一数据源，加档自动归组）
TABLE_PROFILES = ["painted_steel", "reflective", "white_paper"]
TRAY_PROFILES = ["foam_board", "tray_default"]


@pytest.fixture
def rig():
    """面板 + 共享渲染状态（默认激活档）+ 生产出图服务。

    返回 (render_state, TestClient)——断言读写同一 RenderState。
    """
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    app = create_panel_app(world, capture, render_state=state)
    return state, TestClient(app)


# ---------- GET 材质清单 ----------


def test_get_materials_lists_surfaces(rig) -> None:
    """GET /api/materials：两 surface 各给 active（RenderState 运行态）与 available
    （按档案 surface 字段归组——桌面 3 档不含托盘档、托盘 2 档，不硬编码清单）；
    profiles 携带完整档案（#923：前端 label 与 applyMaterials 消费，无运行时 fetch）。"""
    _state, client = rig
    body = client.get("/api/materials").json()
    assert set(body["surfaces"]) == {"table", "tray_board"}
    assert body["surfaces"]["table"]["active"] == "painted_steel"
    assert body["surfaces"]["tray_board"]["active"] == "tray_default"
    # per-surface 归组：桌面只见桌面三档、托盘只见托盘两档（跨组不混入）
    assert body["surfaces"]["table"]["available"] == TABLE_PROFILES
    assert body["surfaces"]["tray_board"]["available"] == TRAY_PROFILES
    assert "tray_default" not in body["surfaces"]["table"]["available"]
    # profiles：完整档案随响应携带（label 供下拉、参数供 applyMaterials）
    assert body["profiles"]["table"]["painted_steel"]["label"] == "喷漆钢板"
    assert body["profiles"]["table"]["painted_steel"]["surface"] == "table"
    assert set(body["profiles"]) == {"table", "tray_board"}


def test_static_materials_route_serves_profiles(rig) -> None:
    """静态路由 /materials/<名>.json 供归档查阅（运行时渲染不 fetch，#923 后保留
    为档案的 HTTP 通道——人查/工具查）。"""
    _state, client = rig
    response = client.get("/materials/painted_steel.json")
    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "painted_steel"
    assert body["surface"] == "table"  # 归组字段随档案直出（schema 锁定）
    assert {"baseColor", "metalness", "roughness", "clearcoat", "clearcoatRoughness"} <= set(body)


# ---------- POST 激活（写共享 RenderState） ----------


def test_post_materials_activate_writes_shared_render_state(rig) -> None:
    """POST 激活写共享 RenderState（CAPTURE 与面板预览两个出图链路同一状态源，
    下次出图经快照载荷的完整档案同步生效），GET 跟随。"""
    state, client = rig
    response = client.post("/api/materials/activate", json={"surface": "table", "material": "reflective"})
    assert response.status_code == 200
    assert response.json()["materials"] == {"table": "reflective", "tray_board": "tray_default"}
    assert dict(state.view().materials) == {"table": "reflective", "tray_board": "tray_default"}
    assert client.get("/api/materials").json()["surfaces"]["table"]["active"] == "reflective"


def test_post_materials_activate_tray_board(rig) -> None:
    """tray_board surface 与 table 同一激活机制（#1415 面板出双下拉，API 切换能力
    覆盖托盘板；激活写共享 RenderState，GET 跟随）。"""
    state, client = rig
    response = client.post("/api/materials/activate", json={"surface": "tray_board", "material": "foam_board"})
    assert response.status_code == 200
    assert response.json()["materials"] == {"table": "painted_steel", "tray_board": "foam_board"}
    assert dict(state.view().materials) == {"table": "painted_steel", "tray_board": "foam_board"}
    assert client.get("/api/materials").json()["surfaces"]["tray_board"]["active"] == "foam_board"


# ---------- 非法 body（缺字段/非字符串/未知 surface/档案不存在 → 422） ----------


def test_post_materials_missing_field_422(rig) -> None:
    """缺 surface / material 字段 → pydantic 422。"""
    _state, client = rig
    assert client.post("/api/materials/activate", json={}).status_code == 422
    assert client.post("/api/materials/activate", json={"surface": "table"}).status_code == 422
    assert client.post("/api/materials/activate", json={"material": "white_paper"}).status_code == 422


def test_post_materials_non_string_422(rig) -> None:
    """surface / material 非字符串（数字）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/materials/activate", json={"surface": 1, "material": "white_paper"}).status_code == 422
    assert client.post("/api/materials/activate", json={"surface": "table", "material": 2}).status_code == 422


def test_post_materials_unknown_surface_422(rig) -> None:
    """surface 不在白名单（table/tray_board）→ 422（服务端单一来源 mount.MATERIAL_SURFACES）。"""
    state, client = rig
    response = client.post("/api/materials/activate", json={"surface": "slot", "material": "painted_steel"})
    assert response.status_code == 422
    # 非法请求不改变运行态
    assert dict(state.view().materials) == {"table": "painted_steel", "tray_board": "tray_default"}


def test_post_materials_unknown_profile_422(rig) -> None:
    """material 不在该 surface 归组的档案名内 → 422：不存在的档案 + 跨组档案
    （如把托盘档 tray_default 激活到桌面、把桌面档激活到托盘）都不放行
    （单一校验源 = MaterialCatalog.profile）。"""
    _state, client = rig
    for bad in ("no_such_profile", ""):
        response = client.post("/api/materials/activate", json={"surface": "table", "material": bad})
        assert response.status_code == 422
    # 跨组档案（存在但不属于该 surface）
    assert (
        client.post("/api/materials/activate", json={"surface": "table", "material": "tray_default"}).status_code == 422
    )
    assert (
        client.post("/api/materials/activate", json={"surface": "tray_board", "material": "painted_steel"}).status_code
        == 422
    )


# ---------- 视图载荷附加 materials（#457 scene_locked 先例） ----------


def test_panel_view_carries_materials_and_follows_switch(rig) -> None:
    """GET /api/panel/view 附加 materials 字段（{surface: 完整档案}，app 层附加，
    值 = RenderState 运行态——applyMaterials 直接消费完整档案，#923）；
    POST 激活后视图载荷跟随（table/tray_board 两 surface 同一条回读链路，#1415）。"""
    _state, client = rig
    materials = client.get("/api/panel/view").json()["materials"]
    assert materials["table"]["name"] == "painted_steel"
    assert materials["tray_board"]["name"] == "tray_default"
    client.post("/api/materials/activate", json={"surface": "table", "material": "reflective"})
    client.post("/api/materials/activate", json={"surface": "tray_board", "material": "foam_board"})
    view_materials = client.get("/api/panel/view").json()["materials"]
    assert view_materials["table"]["name"] == "reflective"
    assert view_materials["tray_board"]["name"] == "foam_board"


# ---------- 档案目录校验（foam_board 过校验 / 非法档案拒绝，materials.py 唯一校验源） ----------


def test_paper_archives_switch_to_v2() -> None:
    """#1416 white_paper/tray_default 档案切 paper v2（ADR 0027 版本升级流程）：
    两档案过 MaterialCatalog 校验且携带 v2 声明；v2 注册于默认注册表可直接生成
    （生成成功 = 版本对后端链路可用）。"""
    from simulator.render.materials import load_material_catalog
    from simulator.render.textures import generate_surface_texture

    catalog = load_material_catalog()
    for surface, name in (("table", "white_paper"), ("tray_board", "tray_default")):
        profile = catalog.profile(surface, name)
        assert profile.texture == "paper"
        assert profile.texture_spec_version == "v2"
    resources = generate_surface_texture("paper", "v2")
    assert [resource.map_type for resource in resources] == ["albedo", "roughness"]


def test_foam_board_passes_catalog_validation() -> None:
    """#1415 foam_board 档案通过 MaterialCatalog 完整校验：归组 tray_board，
    参数为定稿值（近白 baseColor / clearcoat 终稿 0.6 / roughness ~0.55 /
    foam v1 纹理声明）。"""
    from simulator.render.materials import load_material_catalog

    catalog = load_material_catalog()
    profile = catalog.profile("tray_board", "foam_board")
    assert profile.base_color == 0xF5F5F2
    assert profile.metalness == 0.0
    assert profile.roughness == pytest.approx(0.55)
    # clearcoat 锚定终稿 0.6（主代理裁决：票面区间 0.4~0.6 上限——量测 0.5 档
    # 「差距显眼」不达标；调值需同步 devlog 参数终稿表与裁决记录）
    assert profile.clearcoat == pytest.approx(0.6)
    assert profile.clearcoat_roughness == pytest.approx(0.1)
    assert profile.texture == "foam"
    assert profile.texture_spec_version == "v1"


def test_catalog_rejects_invalid_profiles(tmp_path) -> None:
    """无效档案（缺必需键 / 有界参数越界 / baseColor 非法）→ load_material_catalog
    抛 SimulatorError 带路径（档案是唯一数据源，坏档案必须暴露，不静默回落）。"""
    from simulator.render.materials import load_material_catalog

    good = {
        "name": "ok",
        "label": "好档案",
        "surface": "tray_board",
        "baseColor": "0xf5f5f2",
        "metalness": 0.0,
        "roughness": 0.55,
        "clearcoat": 0.5,
        "clearcoatRoughness": 0.1,
    }
    mutants = (
        {"clearcoat": 1.5},  # 越界
        {"roughness": -0.1},  # 越界
        {"baseColor": "f5f5f2"},  # 非 0xRRGGBB
        {"baseColor": "0xf5f5f2nope"},  # 非 0xRRGGBB
    )
    for mutant in mutants:
        (tmp_path / "bad.json").write_text(json.dumps({**good, **mutant}), encoding="utf-8")
        with pytest.raises(SimulatorError, match="bad.json"):
            load_material_catalog(tmp_path)
        (tmp_path / "bad.json").unlink()
    broken = {k: v for k, v in good.items() if k != "texture"}
    (tmp_path / "missing.json").write_text(
        json.dumps({**broken, "texture": "foam", "texture_spec_version": None}), encoding="utf-8"
    )
    with pytest.raises(SimulatorError, match="missing.json"):
        load_material_catalog(tmp_path)


# ---------- 档案目录缺失（入库目录缺失 = 仓库损坏，不兜底） ----------


def test_create_panel_app_missing_materials_dir_raises(monkeypatch, tmp_path) -> None:
    """simulator_materials/ 目录缺失 → create_panel_app 构造即抛 SimulatorError
    （显式早于 StaticFiles 的 RuntimeError；可本地构造的错误路径必须锁定，不加 skip）。"""
    monkeypatch.setattr(app_module, "MATERIALS_DIR", tmp_path / "nope")
    world = default_world(seed=42)
    with pytest.raises(SimulatorError, match="材质档案目录缺失"):
        create_panel_app(world, make_capture_service(world))
