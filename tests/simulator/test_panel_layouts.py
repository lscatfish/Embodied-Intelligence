# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板布局存档端点测试（issue #507）。

FastAPI TestClient + tmp_path 注入 LayoutStore（绝不碰仓库根 data/sim_layouts）：
GET 列表（names + last）、save（含同名覆盖）、load 端到端（改世界 → 载入回存档值）、
持有中 save/load ok:false + 原因、未知名 404、场景锁载入 409、运动中 save/load 409
（真实在途运动 move_to + busy + stop 驱动，与 test_panel_mount 同手法）。
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service

from robot_protocol.pose import RobotPose
from simulator.motion.motion_executor import MotionExecutor
from simulator.store.layout_store import LayoutStore
from simulator.web.app import create_panel_app
from simulator.world.entities import BlockColor
from simulator.world.layout import default_world


@pytest.fixture
def rig(tmp_path):
    """面板 + 同一 MotionExecutor（time_scale 加速）+ tmp_path 注入的 LayoutStore。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    store = LayoutStore(tmp_path)
    app = create_panel_app(world, make_capture_service(world), executor=executor, layout_store=store)
    return world, store, executor, TestClient(app)


# ---------- 列表 / 保存 ----------


def test_save_lists_and_updates_last(rig) -> None:
    """保存后 GET /api/layouts 含该名且 last 更新；重复保存（同名覆盖）ok。"""
    world, _store, _executor, client = rig
    response = client.post("/api/layouts/save", json={"name": "比赛位"})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "name": "比赛位"}
    data = client.get("/api/layouts").json()
    assert data["names"] == ["比赛位"]
    assert data["last"] == "比赛位"
    # 同名覆盖：仍 ok，列表不重复
    world.workbench.x = 0.1
    world.sync_entities_to_engine()
    response = client.post("/api/layouts/save", json={"name": "比赛位"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert client.get("/api/layouts").json()["names"] == ["比赛位"]


def test_save_multiple_layouts_listed_sorted(rig) -> None:
    _world, _store, _executor, client = rig
    client.post("/api/layouts/save", json={"name": "调试位"})
    client.post("/api/layouts/save", json={"name": "比赛位"})
    data = client.get("/api/layouts").json()
    assert data["names"] == ["比赛位", "调试位"]  # 排序
    assert data["last"] == "比赛位"  # 最后一次保存


# ---------- 载入端到端 ----------


def test_load_restores_saved_snapshot(rig) -> None:
    """改世界（拖走红块）→ 载入存档 → GET /api/snapshot 方块回到存档值。"""
    world, _store, _executor, client = rig
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    saved_x = red.x
    client.post("/api/layouts/save", json={"name": "A"})
    response = client.post("/api/blocks/red/move", json={"x": 0.3, "y": 0.1, "yaw": 0.0})
    assert response.status_code == 200
    assert next(b for b in world.blocks if b.color is BlockColor.RED).x != saved_x
    response = client.post("/api/layouts/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    snap = client.get("/api/snapshot").json()
    red_snap = next(b for b in snap["blocks"] if b["color"] == "red")
    assert red_snap["x"] == pytest.approx(saved_x, abs=1e-3)
    # last 指针随载入刷新
    assert client.get("/api/layouts").json()["last"] == "A"


def test_load_card_image_bytes_roundtrip(rig) -> None:
    """卡片图片字节经 save/load 无损往返（GET /api/cards/1/image 字节一致）。"""
    world, _store, _executor, client = rig
    fake_png = b"\x89PNG\r\n\x1a\n" + bytes(range(16))
    world.task_cards[0].image = fake_png
    client.post("/api/layouts/save", json={"name": "A"})
    world.task_cards[0].image = b""  # 改掉运行态
    response = client.post("/api/layouts/load", json={"name": "A"})
    assert response.status_code == 200
    image_response = client.get("/api/cards/1/image")
    assert image_response.status_code == 200
    assert image_response.content == fake_png


# ---------- 持有中 / 未知名 / 场景锁 / 运动中 ----------


def test_save_load_rejected_while_holding(rig) -> None:
    """持有中保存/载入：ok:false + 原因含「先放下」。"""
    world, _store, _executor, client = rig
    client.post("/api/layouts/save", json={"name": "A"})  # 先存一份供载入用例用
    world.toolhead.holding = world.blocks[0]
    response = client.post("/api/layouts/save", json={"name": "B"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "先放下" in response.json()["reason"]
    response = client.post("/api/layouts/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "先放下" in response.json()["reason"]


def test_load_delete_unknown_name_404(rig) -> None:
    _world, _store, _executor, client = rig
    assert client.post("/api/layouts/load", json={"name": "nope"}).status_code == 404
    assert client.post("/api/layouts/delete", json={"name": "nope"}).status_code == 404


def test_load_corrupt_archive_ok_false_with_reason(rig) -> None:
    """损坏存档 load → ok:false + reason 含文件路径（spec 决策 7 的关键错误语义）。"""
    _world, store, _executor, client = rig
    client.post("/api/layouts/save", json={"name": "A"})
    # 截断 layout.yaml 使存档损坏（列表按文件存在仍列出，载入才失败）
    (store.root / "A" / "layout.yaml").write_text("version: 1\nworkbench: {x: 0.1", encoding="utf-8")
    response = client.post("/api/layouts/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "layout.yaml" in response.json()["reason"]


def test_load_nine_blocks_archive_on_six_block_world_rejected(rig) -> None:
    """块集错配防线（#1421 评审 P1）：六块世界载入九块存档 → ok:false + 原因，
    工作台/方块位姿零改动（apply_layout 写前校验，面板 load 路径兜住不半应用）。"""
    world, store, _executor, client = rig
    # 用同一 store 保存一份九块存档（rig 世界恒六块，块集必然错配）
    nine = default_world(nine_blocks=True, seed=7)
    store.save(nine, "九块")
    before = client.get("/api/snapshot").json()
    last_before = client.get("/api/layouts").json()["last"]
    response = client.post("/api/layouts/load", json={"name": "九块"})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert "块集" in response.json()["reason"]
    # 零改动：工作台/全部方块位姿与载入前逐位一致；last 指针不被失败的 load 改动
    # （apply 抛错不 write_last——load 校验通过但应用被拒的语义也保持指针原值）
    assert client.get("/api/snapshot").json() == before
    assert client.get("/api/layouts").json()["last"] == last_before


def test_load_rejected_when_scene_locked_save_delete_unaffected(rig) -> None:
    """场景锁只锁载入（场景级重摆）；保存/删除不改世界状态不受锁影响。"""
    _world, _store, _executor, client = rig
    client.post("/api/layouts/save", json={"name": "A"})
    client.post("/api/scene/lock", json={"locked": True})
    assert client.post("/api/layouts/load", json={"name": "A"}).status_code == 409
    assert client.post("/api/layouts/save", json={"name": "B"}).status_code == 200
    assert client.post("/api/layouts/delete", json={"name": "A"}).status_code == 200
    assert client.get("/api/layouts").json()["names"] == ["B"]


def test_save_load_rejected_while_motion_busy(tmp_path, wait_until) -> None:
    """运动中拒保存/拒载入：真实在途运动（move_to + busy + stop）→ 409（与工具头调参同纪律）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=1.0)
    store = LayoutStore(tmp_path)
    client = TestClient(create_panel_app(world, make_capture_service(world), executor=executor, layout_store=store))

    async def _run() -> None:
        # 真实在途运动：VERY_SLOW 远目标（距 home ≈1.12m，自然时长 ~45s）持锁秒级，
        # 期间 busy = True，save/load 端点 409；stop() 公开打断，move_to 回 stopped
        target = RobotPose(x=0.5, y=0.3, z=0.2, qw=0.0, qx=1.0, qy=0.0, qz=0.0)
        move_task = asyncio.create_task(executor.move_to(target, "VERY_SLOW"))
        await wait_until(lambda: executor.busy)
        try:
            assert executor.busy is True
            assert client.post("/api/layouts/save", json={"name": "A"}).status_code == 409
            assert client.post("/api/layouts/load", json={"name": "A"}).status_code == 409
        finally:
            executor.stop()
        outcome = await asyncio.wait_for(move_task, timeout=5.0)
        assert outcome.status == "stopped"
        assert executor.busy is False
        # 运动结束后恢复可保存/载入
        assert client.post("/api/layouts/save", json={"name": "A"}).status_code == 200
        assert client.post("/api/layouts/load", json={"name": "A"}).status_code == 200

    asyncio.run(_run())


def test_layouts_endpoints_work_without_executor(tmp_path) -> None:
    """未注入 MotionExecutor 时布局端点照常可用（busy 检查跳过：无运动通道）。"""
    world = default_world(seed=42)
    store = LayoutStore(tmp_path)
    client = TestClient(create_panel_app(world, make_capture_service(world), layout_store=store))
    assert client.post("/api/layouts/save", json={"name": "A"}).status_code == 200
    assert client.post("/api/layouts/load", json={"name": "A"}).status_code == 200
    assert client.get("/api/layouts").json()["last"] == "A"


# ---------- 事件循环红线（#1105：磁盘 I/O to_thread 下放，引擎读/写留在事件循环） ----------


def _off_loop_guard() -> None:
    """to_thread 工作线程无 running loop；在事件循环线程执行即失败（#1105 红线）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    raise AssertionError("磁盘 I/O 不得在事件循环线程执行")


def _on_loop_guard() -> None:
    """引擎读/写必须留在事件循环线程（与 scene.py 纪律一致，#1105 红线）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        raise AssertionError("引擎读/写必须留在事件循环线程执行")


def test_save_offloads_write_to_thread_keeps_snapshot_on_loop(rig, monkeypatch) -> None:
    """save_layout：write_snapshot（磁盘写）在 to_thread 工作线程，snapshot（引擎读）留在
    事件循环——快照捕获与落盘解耦，是 #1105 对「整包 to_thread」建议的修正点。"""
    world, store, _executor, client = rig
    real_write = store.write_snapshot
    real_snapshot = store.snapshot

    def _guarded_write(name: str, data: object) -> None:
        _off_loop_guard()
        real_write(name, data)

    def _guarded_snapshot(world_) -> object:
        _on_loop_guard()
        return real_snapshot(world_)

    monkeypatch.setattr(store, "write_snapshot", _guarded_write)
    monkeypatch.setattr(store, "snapshot", _guarded_snapshot)
    response = client.post("/api/layouts/save", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert store.list_layouts() == ["A"]


def test_load_offloads_read_and_last_to_thread_keeps_apply_on_loop(rig, monkeypatch) -> None:
    """load_layout：load_data/write_last（磁盘 I/O）在 to_thread，apply_layout（引擎重摆）
    留在事件循环（scene.py 纪律：世界变更不离开独占窗口线程）。"""
    world, store, _executor, client = rig
    client.post("/api/layouts/save", json={"name": "A"})  # 先存一份有效存档
    real_load = store.load_data
    real_last = store.write_last
    real_apply = world.apply_layout

    def _guarded_load(name: str) -> object:
        _off_loop_guard()
        return real_load(name)

    def _guarded_last(name: str) -> None:
        _off_loop_guard()
        real_last(name)

    def _guarded_apply(data: object) -> None:
        _on_loop_guard()
        real_apply(data)

    monkeypatch.setattr(store, "load_data", _guarded_load)
    monkeypatch.setattr(store, "write_last", _guarded_last)
    monkeypatch.setattr(world, "apply_layout", _guarded_apply)
    response = client.post("/api/layouts/load", json={"name": "A"})
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_get_and_delete_layouts_offload_io_to_thread(rig, monkeypatch) -> None:
    """get_layouts/delete_layout：列表扫描/read_last/delete 均在 to_thread 工作线程。"""
    _world, store, _executor, client = rig
    client.post("/api/layouts/save", json={"name": "A"})
    real_list = store.list_layouts
    real_last = store.read_last
    real_delete = store.delete

    def _guarded_list() -> list[str]:
        _off_loop_guard()
        return real_list()

    def _guarded_last() -> str | None:
        _off_loop_guard()
        return real_last()

    def _guarded_delete(name: str) -> None:
        _off_loop_guard()
        real_delete(name)

    monkeypatch.setattr(store, "list_layouts", _guarded_list)
    monkeypatch.setattr(store, "read_last", _guarded_last)
    monkeypatch.setattr(store, "delete", _guarded_delete)
    data = client.get("/api/layouts").json()
    assert data["names"] == ["A"]
    assert client.post("/api/layouts/delete", json={"name": "A"}).status_code == 200
