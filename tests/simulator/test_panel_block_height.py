# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板方块高度端点测试（#1422：逐块高度可调，随畸变/fov 旋钮链路）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/blocks/height + save/reload——
读写世界块 height（引擎盒体尺寸构造期烘焙，调参 = 世界写 + 引擎重建——运动中 409、
持有中 409、未知颜色 404、越界 10~60mm 外 422），保存经
`ProfileStore.merge_into_active` 把当前世界逐块高度合并写入激活档案 blocks 节
（{color: {height}}，其余节保留）、重置经 resolved_block_heights 解析档案值
（缺节/缺色 = 默认等高 30mm）并重建引擎。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造 I/O），无浏览器环境可跑；快照 blocks[].height 携带的契约
由 tests/simulator/test_world_model.py 锁定。

档案根经 create_panel_app 的 profile_store 参数注入 tmp_path（测试不写真实
data/sim_profiles/）。世界写入端点照 mount.py 前置：运动中 409（快路径） +
scene_write_window 独占（不注入 executor 时退化为动画让位，409 分支查
MotionExecutor.busy 不可达）。
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.store.profile_store import DEFAULT_PROFILE_NAME, ProfileStore, default_profile
from simulator.web.app import create_panel_app
from simulator.world.entities import BlockColor
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, DEFAULT_BLOCK_HEIGHT_BY_COLOR, default_world
from simulator.world.world import TABLE_SURFACE_Z


@pytest.fixture
def rig(tmp_path):
    """面板 + 六块默认世界（默认等高 30mm）+ tmp 激活档案根。返回 (world, TestClient)。"""
    world = default_world(seed=42)
    # 共享同一 RenderState 实例（生产 app.py 契约：CAPTURE 与面板两个出图链路
    # 消费同一运行态；同 test_panel_profiles 装配）
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    return world, TestClient(app)


def _heights(world) -> dict:
    return {b.color.value: b.height for b in world.blocks}


# ---------- GET 当前逐块高度 ----------


def test_get_block_heights_returns_defaults(rig) -> None:
    """GET /api/blocks/height 返回世界当前逐块高度（米；默认 = 等高布局高度，
    六块统一默认块高 16mm，2026-09-27 实测）。"""
    world, client = rig
    data = client.get("/api/blocks/height").json()
    assert data["heights"] == _heights(world)
    heights_mm = [round(h * 1000.0) for h in data["heights"].values()]
    assert heights_mm == [round(DEFAULT_BLOCK_HEIGHT * 1000.0)] * 6  # 默认等高（实测 16mm）


# ---------- POST 实时调参（世界写 + 引擎重建） ----------


def test_post_block_height_rebuilds_engine(rig) -> None:
    """POST 高度 → 世界块 height 与引擎盒体几何生效（顶面 = z + height）：
    GET 跟随 + 面板视图 blocks[].height 携带（渲染消费同源）。"""
    world, client = rig
    response = client.post("/api/blocks/height", json={"color": "red", "height": 0.045})
    assert response.status_code == 200
    assert response.json()["heights"]["red"] == pytest.approx(0.045)
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    assert red.height == pytest.approx(0.045)
    world.step(50)
    assert red.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)  # 底面贴台面
    pose = world.block_pose(red)
    assert pose.z == pytest.approx(red.z + red.height / 2.0, abs=1e-3)  # 顶面 = z + height
    view_block = next(b for b in world.panel_view()["blocks"] if b["color"] == "red")
    assert view_block["height"] == pytest.approx(0.045)


def test_post_block_height_out_of_range_422(rig) -> None:
    """越界（10~60mm 外）→ 422；世界高度不变。"""
    world, client = rig
    for height in (0.005, 0.09):
        assert client.post("/api/blocks/height", json={"color": "red", "height": height}).status_code == 422
    assert _heights(world) == {b.color.value: b.height for b in world.blocks}


def test_post_block_height_unknown_color_404(rig) -> None:
    """未知颜色（block id 非法 / 六块世界不存在青块）→ 404。"""
    world, client = rig
    assert client.post("/api/blocks/height", json={"color": "black", "height": 0.03}).status_code == 404
    assert client.post("/api/blocks/height", json={"color": "cyan", "height": 0.03}).status_code == 404


def test_post_block_height_non_numeric_and_missing_422(rig) -> None:
    """非数值 / 缺字段 → pydantic 422。"""
    _world, client = rig
    assert client.post("/api/blocks/height", json={"color": "red", "height": "tall"}).status_code == 422
    assert client.post("/api/blocks/height", json={"color": "red"}).status_code == 422


def test_post_block_height_held_block_409(rig) -> None:
    """被吸盘持有的方块拒调高度 → 409（weld 与新盒体几何冲突，先放下再调）。"""
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    # 直接经世界层抓取（公开 API：grip 前置下探）
    from sim_world_testkit import _grip_block

    _grip_block(world, block)
    response = client.post("/api/blocks/height", json={"color": "red", "height": 0.045})
    assert response.status_code == 409
    assert "持有中" in response.json()["detail"]
    assert block.height != 0.045  # 世界未变


def test_post_and_reload_rejected_while_motion_busy(tmp_path, wait_until) -> None:
    """运动中拒调（S2-7 覆盖缺口）：真实在途运动时 /api/blocks/height 调参与
    reload（引擎重建会抽掉插值循环脚下状态）返 409——与 mount.py 调参端点同款
    前置；profiles 载入同样 409（重建前置先于任何应用）。"""
    import asyncio

    from robot_protocol.pose import RobotPose
    from simulator.motion.motion_executor import MotionExecutor
    from simulator.store.profile_store import ProfileStore, default_profile

    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=1.0)
    # 共享同一 RenderState 实例（生产 app.py 契约，同 rig 装配）
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    app = create_panel_app(world, capture, render_state=state, profile_store=store, executor=executor)
    client = TestClient(app)

    async def _run() -> None:
        # 真实在途运动：VERY_SLOW 远目标持锁秒级，期间 busy = True
        target = RobotPose(x=0.5, y=0.3, z=0.2, qw=0.0, qx=1.0, qy=0.0, qz=0.0)
        move_task = asyncio.create_task(executor.move_to(target, "VERY_SLOW"))
        await wait_until(lambda: executor.busy)
        try:
            assert executor.busy is True
            assert client.post("/api/blocks/height", json={"color": "red", "height": 0.045}).status_code == 409
            assert client.post("/api/blocks/height/reload", json={}).status_code == 409
            assert client.post("/api/profiles/load", json={"name": DEFAULT_PROFILE_NAME}).status_code == 409
        finally:
            executor.stop()
        outcome = await asyncio.wait_for(move_task, timeout=5.0)
        assert outcome.status == "stopped"
        assert executor.busy is False
        # 运动结束后恢复可调
        assert client.post("/api/blocks/height", json={"color": "red", "height": 0.045}).status_code == 200

    asyncio.run(_run())


# ---------- 保存写回激活档案 / 重置（tmp 档案根） ----------


def test_save_block_heights_writes_active_profile_and_reload_restores(rig, tmp_path) -> None:
    """保存：当前世界逐块高度写入激活档案 blocks 节（其余节保留）；重置：从激活
    档案重读解析（缺色 = 默认布局高度）并重建引擎（改运行态 → 保存 → 再改 →
    重置 → 回到保存值）。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    world, client = rig
    client.post("/api/blocks/height", json={"color": "red", "height": 0.045})
    # 保存前档案不变（调参不自动落盘，#469 定案）
    assert store.load_data(DEFAULT_PROFILE_NAME).blocks == {}
    assert client.post("/api/blocks/height/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert dict(profile.blocks["red"]) == {"height": 0.045}
    assert store.read_active() == DEFAULT_PROFILE_NAME
    # 其余颜色也已全量落档（保存 = 当前世界逐块高度快照）
    for color, height in _heights(world).items():
        assert dict(profile.blocks[color]) == {"height": height}
    # 改运行态 → 重置 → 回保存值（红块 0.045，蓝块未覆盖 → 档案未提及 → 默认布局高度）
    client.post("/api/blocks/height", json={"color": "blue", "height": 0.03})
    assert client.post("/api/blocks/height/reload").status_code == 200
    assert _heights(world) == {
        color.value: 0.045 if color is BlockColor.RED else DEFAULT_BLOCK_HEIGHT_BY_COLOR[color]
        for color in (b.color for b in world.blocks)
    }


def test_save_block_heights_preserves_other_profile_sections(rig, tmp_path) -> None:
    """保存只覆盖 blocks 节（merge_into_active 读-改-写）：畸变/fov/exposure/线宽/
    材质原值保留；高度经负载式合并保持未覆盖颜色。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    _world, client = rig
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
        blocks={"cyan": {"height": 0.024}},
    )
    store.save(DEFAULT_PROFILE_NAME, custom)
    assert client.post("/api/blocks/height/save").status_code == 200
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert dict(profile.blocks["cyan"]) == {"height": 0.024}  # 世界无青块 → 保留未覆盖
    assert profile.blocks["red"]["height"] == pytest.approx(
        DEFAULT_BLOCK_HEIGHT_BY_COLOR[BlockColor.RED]
    )  # 世界红块默认高（2026-09-27 实测 16mm）落档（等高）
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(55.0)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
