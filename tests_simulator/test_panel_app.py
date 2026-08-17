"""仿真 Web 面板 REST 契约测试（issue #407）。

FastAPI TestClient（httpx）直测 create_panel_app：快照 schema 与 SimWorld.snapshot
一致；裁判操作写世界状态且快照立即可见；工作台锁定语义；任务卡图片上传/取回；
randomize 带种子可复现；reset 就地重置为默认布局（不替换世界对象）。
不测 JS；静态文件仅做存在性轻量断言。
"""

from __future__ import annotations

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from simulator import BlockColor, BlockState, PinholeRenderer, default_world
from simulator.layout import TRAY_DEFAULT_X, TRAY_DEFAULT_Y
from simulator.web import create_panel_app
from simulator.web.app import STATIC_DIR


@pytest.fixture
def rig():
    world = default_world(seed=42)
    app = create_panel_app(world, PinholeRenderer(seed=1))
    return world, TestClient(app)


def _jpeg_bytes() -> bytes:
    """造一张合法 JPEG 字节（任务卡上传用）。"""
    image = np.full((24, 32, 3), 200, dtype=np.uint8)
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok
    return bytes(buffer)


# ---------- 快照与画面 ----------


def test_snapshot_matches_world_schema(rig) -> None:
    world, client = rig
    response = client.get("/api/snapshot")
    assert response.status_code == 200
    assert response.json() == world.snapshot()


def test_frame_jpeg_returns_rendered_image(rig) -> None:
    _world, client = rig
    response = client.get("/api/frame.jpeg")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert response.content[:2] == b"\xff\xd8"  # JPEG magic
    decoded = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    assert decoded.shape[:2] == (960, 1280)


# ---------- 裁判模式：移动 ----------


def test_move_block_updates_world_and_snapshot(rig) -> None:
    world, client = rig
    response = client.post("/api/blocks/red/move", json={"x": -0.15, "y": 0.05, "yaw": 0.3})
    assert response.status_code == 200
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    assert (block.x, block.y, block.yaw) == pytest.approx((-0.15, 0.05, 0.3))
    snap_block = next(b for b in response.json()["blocks"] if b["color"] == "red")
    assert snap_block["x"] == pytest.approx(-0.15)


def test_move_block_unknown_color_404(rig) -> None:
    _world, client = rig
    assert client.post("/api/blocks/cyan/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 404


def test_move_gripped_block_rejected(rig) -> None:
    world, client = rig
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    block.state = BlockState.GRIPPED
    world.toolhead.holding = block
    assert client.post("/api/blocks/red/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409


def test_move_block_into_slot_marks_in_slot(rig) -> None:
    world, client = rig
    slot_x, slot_y = world.tray.slot_center(BlockColor.RED)
    response = client.post("/api/blocks/red/move", json={"x": slot_x, "y": slot_y, "yaw": 0.0})
    assert response.status_code == 200
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    assert block.state is BlockState.IN_SLOT


def test_move_tray(rig) -> None:
    world, client = rig
    response = client.post("/api/tray/move", json={"x": 0.1, "y": -0.1, "yaw": 0.5})
    assert response.status_code == 200
    assert (world.tray.x, world.tray.y, world.tray.yaw) == pytest.approx((0.1, -0.1, 0.5))


def test_move_card(rig) -> None:
    world, client = rig
    response = client.post("/api/cards/1/move", json={"x": 0.02, "y": 0.2, "yaw": -0.2})
    assert response.status_code == 200
    card = next(c for c in world.task_cards if c.slot_index == 1)
    assert (card.x, card.y, card.yaw) == pytest.approx((0.02, 0.2, -0.2))
    assert client.post("/api/cards/9/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 404


# ---------- 裁判模式：工作台锁定 ----------


def test_workbench_locked_rejects_move_then_unlock_allows(rig) -> None:
    world, client = rig
    assert world.workbench.locked is True  # 默认锁定
    assert client.post("/api/workbench/move", json={"x": -0.4, "y": 0.1, "yaw": 0.0}).status_code == 409

    response = client.post("/api/workbench/lock", json={"locked": False})
    assert response.status_code == 200
    assert world.workbench.locked is False

    response = client.post("/api/workbench/move", json={"x": -0.4, "y": 0.1, "yaw": 0.2})
    assert response.status_code == 200
    assert (world.workbench.x, world.workbench.y, world.workbench.yaw) == pytest.approx((-0.4, 0.1, 0.2))

    client.post("/api/workbench/lock", json={"locked": True})
    assert client.post("/api/workbench/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 409


# ---------- 裁判模式：任务卡图片 ----------


def test_card_image_upload_and_fetch(rig) -> None:
    world, client = rig
    # 未上传时取图 404
    assert client.get("/api/cards/1/image").status_code == 404

    payload = _jpeg_bytes()
    response = client.post("/api/cards/1/image", content=payload, headers={"Content-Type": "application/octet-stream"})
    assert response.status_code == 200
    card = next(c for c in world.task_cards if c.slot_index == 1)
    assert card.image == payload
    # 快照引用变化：字节图片不内嵌，给 <bytes:N> 引用
    snap_card = next(c for c in response.json()["task_cards"] if c["slot_index"] == 1)
    assert snap_card["image"] == f"<bytes:{len(payload)}>"

    fetched = client.get("/api/cards/1/image")
    assert fetched.status_code == 200
    assert fetched.headers["content-type"] == "image/jpeg"
    assert fetched.content == payload


def test_frame_renders_uploaded_card_texture(rig) -> None:
    """上传任务卡图片后 /api/frame.jpeg 仍正常出图（渲染管线吃下上传贴图）。"""
    _world, client = rig
    client.post("/api/cards/2/image", content=_jpeg_bytes(), headers={"Content-Type": "image/jpeg"})
    response = client.get("/api/frame.jpeg")
    assert response.status_code == 200
    assert response.content[:2] == b"\xff\xd8"
    decoded = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    assert decoded.shape[:2] == (960, 1280)


def test_card_image_empty_body_rejected(rig) -> None:
    _world, client = rig
    assert client.post("/api/cards/1/image", content=b"").status_code == 400


# ---------- 裁判模式：随机与重置 ----------


def test_randomize_with_seed_reproducible(rig) -> None:
    world, client = rig
    first = client.post("/api/randomize", json={"seed": 7}).json()
    client.post("/api/randomize", json={"seed": 999})
    second = client.post("/api/randomize", json={"seed": 7}).json()
    assert first == second
    assert first["workbench"]["x"] == world.workbench.x


def test_randomize_without_seed_changes_layout(rig) -> None:
    world, client = rig
    before = (world.workbench.x, world.workbench.y, world.workbench.yaw)
    client.post("/api/randomize", json={})
    after = (world.workbench.x, world.workbench.y, world.workbench.yaw)
    assert before != after


def test_reset_restores_default_layout_in_place(rig) -> None:
    world, client = rig
    # 先搅乱：解锁拖工作台 + 移方块/托盘 + 上传任务卡图 + 借用灯光状态
    client.post("/api/workbench/lock", json={"locked": False})
    client.post("/api/workbench/move", json={"x": 0.3, "y": 0.3, "yaw": 1.0})
    client.post("/api/blocks/blue/move", json={"x": -0.22, "y": 0.12, "yaw": 0.9})
    client.post("/api/tray/move", json={"x": 0.0, "y": 0.1, "yaw": 0.4})
    client.post("/api/cards/1/image", content=_jpeg_bytes(), headers={"Content-Type": "image/jpeg"})
    world.toolhead.light_on = True

    response = client.post("/api/reset")
    assert response.status_code == 200

    fresh = default_world()
    assert world.snapshot() == fresh.snapshot()
    # 就地重置：世界与实体对象身份不变（引用注入不被打断）
    assert client.get("/api/snapshot").json() == fresh.snapshot()
    assert world.tray.x == pytest.approx(TRAY_DEFAULT_X)
    assert world.tray.y == pytest.approx(TRAY_DEFAULT_Y)


# ---------- 静态文件 ----------


def test_static_files_served(rig) -> None:
    _world, client = rig
    assert (STATIC_DIR / "index.html").is_file()
    assert (STATIC_DIR / "app.js").is_file()
    assert client.get("/").status_code == 200
    assert client.get("/app.js").status_code == 200


def test_toolhead_drawing_follows_mount_convention() -> None:
    """工具头绘制方向约定（issue #456 回归防护，ADR 0018）。

    法兰朝下姿态 (0,1,0,0) 的旋转矩阵为 diag(1,-1,-1)：法兰局部 +Z = 基系下方。
    吸盘必须由快照 suction 几何（安装点 + 轴向量 × 长度）驱动画在局部 +Z 侧，
    相机盒按快照 camera 偏移摆放——曾把吸盘画到局部 -Z（基系上方）、相机盒落到
    法兰下方且默认零偏移与法兰重合不可见。
    """
    source = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    # 方向约定注释必须在（防再次画反无说明）
    assert "局部 +Z = 基系下方" in source
    # 吸盘几何由服务端快照解算驱动（前端不重复倾斜数学）
    assert "snap.toolhead.suction" in source
    assert "addScaledVector(axis, suction.rest_length" in source
    # 被吸方块高度用服务端解算的当前吸嘴尖（含倾斜/压缩，与吸附判定同口径）
    assert "suction.tip_base" in source
    # 相机盒位置/姿态来自快照安装参数
    assert "snap.toolhead.camera" in source
    assert "cameraBox.position.set(cam.dx, cam.dy, cam.dz)" in source
