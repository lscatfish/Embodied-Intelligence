# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板设备档案端点测试（issue #1411；#1413/#1414 五节 + #1422 blocks 节）。

FastAPI TestClient + tmp_path 注入 ProfileStore（绝不碰仓库根 data/sim_profiles）：
GET 列表（names + active）、save（当前运行态五 + blocks 节组装——畸变/线宽/视场角/
通光量/材质/逐块高度（世界读）+ 同名覆盖保留其余节 + 写激活指针）、load（档案各节
→ RenderState 批量应用 + **blocks 节 → world.apply_block_heights 世界写**（#1422：
运动中 409 + scene_write_window + 持有拒绝）+ 写激活指针）、delete（未知名 404 +
删除激活档案清指针）、损坏档案 ok:false + 原因、未知名 404、操作流程闭环（新建 →
调参 → 保存 → 切换 → 切回参数还原）、事件循环红线（store 磁盘 I/O to_thread 下放、
RenderState 读写与高度世界写留在事件循环，#1105）。

渲染链路用 render_testkit.make_capture_service + make_render_state（生产
CaptureService/RenderState + FakeJpegRenderer 只伪造浏览器 I/O），与
test_panel_tray_print.py 同款装配（共享同一 RenderState 实例）。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.config.mount import DEFAULT_CAMERA_FOV_DEG, DEFAULT_TRAY_LINE_WIDTH_M
from simulator.store.profile_store import ProfileStore, default_profile
from simulator.web.app import create_panel_app
from simulator.world.entities import BlockColor
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, default_world
from simulator.world.world import TABLE_SURFACE_Z


@pytest.fixture
def rig(tmp_path):
    """面板 + 六块默认世界（差异化默认高度）+ 共享 RenderState + tmp_path 注入的 ProfileStore。"""
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state)
    store = ProfileStore(tmp_path)
    app = create_panel_app(world, capture, profile_store=store, render_state=state)
    return world, state, store, TestClient(app)


def _distortion(k1: float) -> dict:
    """畸变请求体（k1 指定、其余键 0；键名与 yaml/GLSL 一致）。"""
    return {"k1": k1, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}


# ---------- 列表 / 保存 ----------


def test_save_lists_and_updates_active(rig) -> None:
    """保存后 GET /api/profiles 含该名且 active 更新为档案名。"""
    _world, _state, _store, client = rig
    response = client.post("/api/profiles/save", json={"name": "默认调参"})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "name": "默认调参"}
    data = client.get("/api/profiles").json()
    assert data["names"] == ["默认调参"]
    assert data["active"] == "默认调参"
    # 同名覆盖：仍 ok，列表不重复
    response = client.post("/api/profiles/save", json={"name": "默认调参"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert client.get("/api/profiles").json()["names"] == ["默认调参"]


def test_save_multiple_profiles_listed_sorted(rig) -> None:
    _world, _state, _store, client = rig
    client.post("/api/profiles/save", json={"name": "调试档"})
    client.post("/api/profiles/save", json={"name": "比赛档"})
    data = client.get("/api/profiles").json()
    assert data["names"] == ["比赛档", "调试档"]  # 排序
    assert data["active"] == "比赛档"  # 最后一次保存


def test_save_embeds_current_render_sections(rig) -> None:
    """保存 = 当前运行态六节入库：畸变/线宽/相机视场角/通光量/材质 + **blocks 节
    （#1422 逐块高度从世界当前值读）**（camera.focal 为预留；#1413 视场角、#1414
    通光量与畸变/线宽同节语义）。"""
    _world, _state, store, client = rig
    client.post("/api/camera/distortion", json=_distortion(0.02))
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0003})
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 52.0})
    client.post("/api/camera/exposure", json={"exposure": 1.5})
    client.post("/api/materials/activate", json={"surface": "table", "material": "white_paper"})
    response = client.post("/api/profiles/save", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    profile = store.load_data("A")
    assert dict(profile.camera["distortion"]) == {"k1": 0.02, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    assert profile.camera["focal"] == {}
    assert profile.camera["exposure"] == pytest.approx(1.5)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(52.0)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0003)
    assert profile.materials == {"table": "white_paper", "tray_board": "tray_default"}
    # blocks 节 = 世界当前逐块高度（#1422：保存 = 运行态显式写回，从世界读）
    assert {color: dict(spec) for color, spec in profile.blocks.items()} == {
        b.color.value: {"height": b.height} for b in _world.blocks
    }


def test_save_preserves_other_sections_when_existing(rig) -> None:
    """同名保存覆盖六节（畸变/线宽/视场角/通光量/材质 + blocks 节——#1422 起
    blocks 从世界读、覆盖档案原值，不再透传保留）：focal 预留节保留档案原值。"""
    _world, _state, store, client = rig
    # 手工预置一份带 blocks 内容与视场角 70°、通光量 2.0 的档案（store.save 走同源校验）
    custom_camera = dict(default_profile().camera)
    custom_camera["horizontal_fov_deg"] = 70.0
    custom_camera["exposure"] = 2.0
    store.save(
        "A",
        replace(
            default_profile(),
            camera=custom_camera,
            blocks={"red": {"height": 0.03}},
        ),
    )
    client.post("/api/camera/distortion", json=_distortion(0.01))
    response = client.post("/api/profiles/save", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    profile = store.load_data("A")
    assert profile.camera["focal"] == {}  # 保留（空映射仍是当前唯一合法值）
    assert profile.camera["exposure"] == pytest.approx(1.0)  # 覆盖为当前运行态（默认 1.0）
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(DEFAULT_CAMERA_FOV_DEG)  # 覆盖为当前运行态
    # blocks 覆盖为世界当前六块高度（预置的红 0.03 被世界红块默认 26mm 覆盖）
    assert set(profile.blocks) == {b.color.value for b in _world.blocks}
    assert dict(profile.blocks["red"]) == {"height": _world.blocks[0].height}
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.01)  # 覆盖
    assert profile.tray_print["ring_line_width"] == pytest.approx(DEFAULT_TRAY_LINE_WIDTH_M)


def test_save_corrupt_existing_ok_false(rig) -> None:
    """已存在档案损坏 → save ok:false + 原因（先取出失败，不静默覆盖损坏档案）。"""
    _world, _state, store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    (store.root / "A.yaml").write_text("version: 1\ncamera: {x: 0.1", encoding="utf-8")
    response = client.post("/api/profiles/save", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "A.yaml" in response.json()["reason"]


# ---------- 载入端到端 ----------


def test_load_applies_render_state(rig) -> None:
    """载入档案 → RenderState 五节批量生效（畸变/线宽/视场角/通光量/材质）+ blocks
    节世界写（高度与默认一致时零操作），成功写激活指针。"""
    _world, state, store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})  # 默认值档案
    assert store.read_active() == "A"
    # 改走运行态（调参）
    client.post("/api/camera/distortion", json=_distortion(0.05))
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0004})
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 50.0})
    client.post("/api/camera/exposure", json={"exposure": 2.0})
    client.post("/api/materials/activate", json={"surface": "table", "material": "white_paper"})
    response = client.post("/api/profiles/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "name": "A"}
    view = state.view()
    assert view.distortion == pytest.approx((0.0, 0.0, 0.0, 0.0, 0.0))  # 回到档案值
    assert view.tray_line_width == pytest.approx(DEFAULT_TRAY_LINE_WIDTH_M)
    assert view.camera_fov_deg == pytest.approx(DEFAULT_CAMERA_FOV_DEG)  # 回到档案值（默认 = 实机口径，#1904）
    assert view.exposure == pytest.approx(1.0)  # 回到档案值（默认 1.0）
    assert view.materials == {"table": "painted_steel", "tray_board": "tray_default"}
    assert store.read_active() == "A"  # 载入后指针刷新（对齐布局 load 刷 last）


def test_profile_lifecycle_roundtrip(rig) -> None:
    """闭环：新建默认档案 → 调参 → 另存新档案 → 切回还原 → 切到调参档案还原调参值。"""
    _world, state, _store, client = rig
    client.post("/api/profiles/save", json={"name": "基线"})  # 默认运行态 → 基线档案
    # 调参（畸变/线宽/视场角/通光量/材质一一改掉）
    client.post("/api/camera/distortion", json=_distortion(0.1))
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.00035})
    client.post("/api/camera/fov", json={"horizontal_fov_deg": 48.0})
    client.post("/api/camera/exposure", json={"exposure": 2.5})
    client.post("/api/materials/activate", json={"surface": "table", "material": "white_paper"})
    client.post("/api/profiles/save", json={"name": "调参后"})  # 调参后运行态 → 调参档案
    # 切回基线：参数还原
    assert client.post("/api/profiles/load", json={"name": "基线"}).json()["ok"] is True
    view = state.view()
    assert view.distortion == pytest.approx((0.0, 0.0, 0.0, 0.0, 0.0))
    assert view.tray_line_width == pytest.approx(DEFAULT_TRAY_LINE_WIDTH_M)
    assert view.camera_fov_deg == pytest.approx(DEFAULT_CAMERA_FOV_DEG)
    assert view.exposure == pytest.approx(1.0)
    assert view.materials == {"table": "painted_steel", "tray_board": "tray_default"}
    # 切到调参后档案：调参值还原
    assert client.post("/api/profiles/load", json={"name": "调参后"}).json()["ok"] is True
    view = state.view()
    assert view.distortion == pytest.approx((0.1, 0.0, 0.0, 0.0, 0.0))
    assert view.tray_line_width == pytest.approx(0.00035)
    assert view.camera_fov_deg == pytest.approx(48.0)
    assert view.exposure == pytest.approx(2.5)
    assert view.materials == {"table": "white_paper", "tray_board": "tray_default"}
    assert client.get("/api/profiles").json()["active"] == "调参后"


def test_profile_load_carries_both_surface_materials(rig) -> None:
    """#1415 双下拉回读链路：档案载入把两 surface 材质整组生效，面板视图载荷
    materials 逐 surface 跟随（{table, tray_board} 均带完整档案——前端
    observers.applyView 按 entries 循环同步两个下拉，服务端数据源在此锁定）。"""
    _world, state, store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    client.post("/api/materials/activate", json={"surface": "table", "material": "white_paper"})
    client.post("/api/materials/activate", json={"surface": "tray_board", "material": "foam_board"})
    client.post("/api/profiles/save", json={"name": "B"})
    assert client.post("/api/profiles/load", json={"name": "B"}).json()["ok"] is True
    assert store.read_active() == "B"
    view = state.view()
    assert view.materials == {"table": "white_paper", "tray_board": "foam_board"}
    payload = client.get("/api/panel/view").json()["materials"]
    assert payload["table"]["name"] == "white_paper"
    assert payload["tray_board"]["name"] == "foam_board"
    assert payload["tray_board"]["label"] == "泡沫板"


# ---------- blocks 节（#1422：载入应用世界高度） ----------


def test_profile_load_applies_block_heights_to_world(rig) -> None:
    """载入档案尾部应用 blocks 节（#1422 裁决）：档案逐块高度经 resolved_block_heights
    解析（缺节/缺色 = 默认等高 16mm）→ 世界块 height 与引擎几何生效
    （红块 45mm：底面贴台面、质心 ≈ height/2）；未覆盖颜色保持默认等高值。"""
    world, _state, store, client = rig
    store.save("调高档", replace(default_profile(), blocks={"red": {"height": 0.045}}))
    response = client.post("/api/profiles/load", json={"name": "调高档"})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "name": "调高档"}
    assert store.read_active() == "调高档"
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    assert red.height == pytest.approx(0.045)
    world.step(50)
    assert red.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)  # 底面贴台面（引擎重建沉降）
    assert world.block_pose(red).z == pytest.approx(red.z + red.height / 2.0, abs=1e-3)
    # 未覆盖颜色保持默认等高值（实测 16mm）
    assert next(b for b in world.blocks if b.color is BlockColor.BLUE).height == pytest.approx(DEFAULT_BLOCK_HEIGHT)


def test_profile_load_held_block_ok_false(rig) -> None:
    """载入档案时被吸盘持有的方块拒调高度 → ok:false + 原因（世界写失败不静默，
    渲染节已应用部分不构造回滚——各节独立语义）。"""
    world, _state, store, client = rig
    store.save("调高档", replace(default_profile(), blocks={"red": {"height": 0.045}}))
    from sim_world_testkit import _grip_block

    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    _grip_block(world, block)
    response = client.post("/api/profiles/load", json={"name": "调高档"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "持有中" in response.json()["reason"]
    assert block.height != 0.045


# ---------- 未知名 / 损坏 / 删除 ----------


def test_load_delete_unknown_name_404(rig) -> None:
    _world, _state, _store, client = rig
    assert client.post("/api/profiles/load", json={"name": "nope"}).status_code == 404
    assert client.post("/api/profiles/delete", json={"name": "nope"}).status_code == 404


def test_invalid_name_save_ok_false_load_delete_404(rig) -> None:
    """非法档案名（白名单之外）：save → ok:false + 原因（不落盘）；load/delete → 404
    （非法名必然不在 names 列表）。两种非法形态：非法字符（路径穿越防护）与 33 字符超长。"""
    _world, _state, _store, client = rig
    for illegal in ("a/b", "a" * 33):
        response = client.post("/api/profiles/save", json={"name": illegal})
        assert response.status_code == 200
        assert response.json()["ok"] is False
        assert "非法档案名" in response.json()["reason"]
        assert client.get("/api/profiles").json()["names"] == []  # 无落盘副作用
        assert client.post("/api/profiles/load", json={"name": illegal}).status_code == 404
        assert client.post("/api/profiles/delete", json={"name": illegal}).status_code == 404


def test_load_corrupt_profile_ok_false_with_reason(rig) -> None:
    """损坏档案 load → ok:false + reason 含文件路径（对齐 layouts 错误语义）。"""
    _world, state, store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    (store.root / "A.yaml").write_text("version: 1\ncamera: {x: 0.1", encoding="utf-8")
    response = client.post("/api/profiles/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "A.yaml" in response.json()["reason"]
    # 列表仍列出（列表按文件存在），active 指针未被改写
    assert client.get("/api/profiles").json()["names"] == ["A"]
    assert state.view().distortion == pytest.approx((0.0, 0.0, 0.0, 0.0, 0.0))


def test_delete_clears_active_pointer(rig) -> None:
    """删除 active 指向的档案 → 激活指针一并清除（对齐布局 delete 清 last）。"""
    _world, _state, _store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    assert client.get("/api/profiles").json()["active"] == "A"
    assert client.post("/api/profiles/delete", json={"name": "A"}).status_code == 200
    data = client.get("/api/profiles").json()
    assert data["names"] == []
    assert data["active"] is None


def test_delete_other_keeps_active_pointer(rig) -> None:
    """删除非激活档案 → 激活指针保持原值。"""
    _world, _state, _store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    client.post("/api/profiles/save", json={"name": "B"})  # active = B
    client.post("/api/profiles/delete", json={"name": "A"})
    data = client.get("/api/profiles").json()
    assert data["names"] == ["B"]
    assert data["active"] == "B"


# ---------- 事件循环红线（#1105：磁盘 I/O to_thread 下放，状态读写留在事件循环） ----------


def _off_loop_guard() -> None:
    """to_thread 工作线程无 running loop；在事件循环线程执行即失败（#1105 红线）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AssertionError("磁盘 I/O 不得在事件循环线程执行")


def _on_loop_guard() -> None:
    """RenderState 读写必须留在事件循环线程（同 layouts 引擎读写纪律，#1105）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        raise AssertionError("RenderState 读写必须留在事件循环线程执行")


def test_get_save_delete_offload_store_io_to_thread(rig, monkeypatch) -> None:
    """get/save/delete：list_profiles/read_active/load_data/save/write_active/delete
    全部在 to_thread 工作线程。"""
    _world, _state, store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    real_list = store.list_profiles
    real_active = store.read_active
    real_save = store.save
    real_delete = store.delete
    real_write_active = store.write_active

    def _guarded_list() -> list[str]:
        _off_loop_guard()
        return real_list()

    def _guarded_active() -> str | None:
        _off_loop_guard()
        return real_active()

    def _guarded_save(name: str, data: object) -> None:
        _off_loop_guard()
        real_save(name, data)  # type: ignore[arg-type]

    def _guarded_write_active(name: str) -> None:
        _off_loop_guard()
        real_write_active(name)

    def _guarded_delete(name: str) -> None:
        _off_loop_guard()
        real_delete(name)

    monkeypatch.setattr(store, "list_profiles", _guarded_list)
    monkeypatch.setattr(store, "read_active", _guarded_active)
    monkeypatch.setattr(store, "save", _guarded_save)
    monkeypatch.setattr(store, "write_active", _guarded_write_active)
    monkeypatch.setattr(store, "delete", _guarded_delete)
    data = client.get("/api/profiles").json()
    assert data["names"] == ["A"]
    assert client.post("/api/profiles/save", json={"name": "B"}).status_code == 200
    assert client.post("/api/profiles/delete", json={"name": "A"}).status_code == 200


def test_load_offloads_store_io_keeps_setters_on_loop(rig, monkeypatch) -> None:
    """load：load_data/write_active 在 to_thread，RenderState setter 留在事件循环
    （含 #1413 新增的 set_camera_fov——四节应用全部留在事件循环）。"""
    _world, state, store, client = rig
    client.post("/api/profiles/save", json={"name": "A"})
    real_load = store.load_data
    real_write_active = store.write_active
    real_set_distortion = state.set_distortion
    real_set_camera_fov = state.set_camera_fov

    def _guarded_load(name: str) -> object:
        _off_loop_guard()
        return real_load(name)

    def _guarded_write_active(name: str) -> None:
        _off_loop_guard()
        real_write_active(name)

    def _guarded_set_distortion(coeffs: object) -> None:
        _on_loop_guard()
        real_set_distortion(coeffs)

    def _guarded_set_camera_fov(fov_deg: object) -> None:
        _on_loop_guard()
        real_set_camera_fov(fov_deg)

    monkeypatch.setattr(store, "load_data", _guarded_load)
    monkeypatch.setattr(store, "write_active", _guarded_write_active)
    monkeypatch.setattr(state, "set_distortion", _guarded_set_distortion)
    monkeypatch.setattr(state, "set_camera_fov", _guarded_set_camera_fov)
    response = client.post("/api/profiles/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
