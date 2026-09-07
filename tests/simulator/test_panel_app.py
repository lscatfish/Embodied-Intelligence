# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板 REST 契约测试（issue #407）。

FastAPI TestClient（httpx）直测 create_panel_app：快照 schema 与 SimWorld.snapshot
一致；裁判操作写世界状态且快照立即可见；工作台锁定语义；任务卡图片上传/取回；
randomize 带种子可复现；reset 就地重置为默认布局（不替换世界对象）；运动中
reset 排队等运动结束再重建（场景写入独占窗口，issue #1098）；场景锁定时
randomize/reset 409（场景级重摆，issue #1108）。
不测 JS；静态文件仅做存在性轻量断言。
"""

from __future__ import annotations

import asyncio

import cv2
import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service

from robot_protocol.pose import RobotPose
from simulator.config.mount import ToolheadMount
from simulator.motion.motion_executor import MotionExecutor
from simulator.web.app import STATIC_DIR, create_panel_app
from simulator.world.entities import BlockColor, BlockState
from simulator.world.layout import TRAY_DEFAULT_X, TRAY_DEFAULT_Y, default_world


@pytest.fixture
def rig():
    world = default_world(seed=42)
    # 渲染器注入假渲染器（只伪造浏览器 I/O，见 render_testkit）：本文件只测面板
    # REST 契约，渲染内容语义由 tests/simulator/render/webgl/ 真实 WebGLRenderer 锁
    app = create_panel_app(world, make_capture_service(world))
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
    assert decoded.shape[:2] == (2048, 3072)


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
    assert client.post("/api/blocks/magenta/move", json={"x": 0.0, "y": 0.0, "yaw": 0.0}).status_code == 404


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
    # 前置：放一方块到板面（落槽），台面留一块对照
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    sx, sy = world.tray.slot_center(BlockColor.BLUE)
    client.post("/api/blocks/blue/move", json={"x": sx, "y": sy, "yaw": 0.0})
    red_before = (red.x, red.y, red.yaw)
    # 先设 yaw（骑板方块随转，刷新基线），再做纯平移：骑板方块随托盘 x/y 同增量平移、
    # yaw 不变、台面方块不动
    client.post("/api/tray/move", json={"x": world.tray.x, "y": world.tray.y, "yaw": 0.5})
    blue_before = (blue.x, blue.y, blue.yaw)
    dx, dy = 0.1 - world.tray.x, -0.1 - world.tray.y
    response = client.post("/api/tray/move", json={"x": 0.1, "y": -0.1, "yaw": 0.5})
    assert response.status_code == 200
    assert (world.tray.x, world.tray.y, world.tray.yaw) == pytest.approx((0.1, -0.1, 0.5))
    # 骑板方块跟随平移（x/y 同增量、yaw 不变），响应视图同步反映
    assert blue.x == pytest.approx(blue_before[0] + dx, abs=1e-3)
    assert blue.y == pytest.approx(blue_before[1] + dy, abs=1e-3)
    assert blue.yaw == pytest.approx(blue_before[2], abs=1e-3)
    view_block = next(b for b in response.json()["blocks"] if b["color"] == "blue")
    assert view_block["x"] == pytest.approx(blue.x, abs=1e-6)
    assert view_block["y"] == pytest.approx(blue.y, abs=1e-6)
    # 台面方块不动
    assert (red.x, red.y, red.yaw) == pytest.approx(red_before)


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
    # 裁判 POST 返回体 = 面板视图载荷（sim 内部通道，issue #482）：任务卡条目不含
    # 内嵌图片（图片经 GET /api/cards/{slot}/image 取回），改断言视图结构
    view_card = next(c for c in response.json()["task_cards"] if c["slot_index"] == 1)
    assert view_card["slot_index"] == 1
    assert "base_x" in view_card
    assert "z" in view_card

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
    assert decoded.shape[:2] == (2048, 3072)


def test_card_image_empty_body_rejected(rig) -> None:
    _world, client = rig
    assert client.post("/api/cards/1/image", content=b"").status_code == 400


def test_card_image_corrupt_upload_rejected_keeps_old(rig) -> None:
    """坏图 422 且旧图保持（#960：上传端只接受可解码图片，非空坏图不是「无图」）。

    随机字节与「合法 PNG 头 + 损坏体」两种坏图都 422；失败后 GET 逐字节等于旧值
    （尚未写 world，不静默清卡也不回落占位）。
    """
    _world, client = rig
    good = _jpeg_bytes()
    assert client.post("/api/cards/1/image", content=good, headers={"Content-Type": "image/jpeg"}).status_code == 200

    for corrupt in (b"plain garbage bytes", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64):
        response = client.post(
            "/api/cards/1/image", content=corrupt, headers={"Content-Type": "application/octet-stream"}
        )
        assert response.status_code == 422
        assert "任务卡 1" in response.json()["detail"]
        fetched = client.get("/api/cards/1/image")
        assert fetched.status_code == 200
        assert fetched.content == good  # 旧字节逐字节保持


def test_card_image_roundtrip_lossless_and_view_payload(rig) -> None:
    """合法图上传后 GET 逐字节一致（原始字节是无损真值，不返回规范化 RGB）。"""
    world, client = rig
    payload = _jpeg_bytes()
    response = client.post("/api/cards/2/image", content=payload, headers={"Content-Type": "image/jpeg"})
    assert response.status_code == 200
    body = response.json()
    assert "task_cards" in body  # 上传成功返回视图载荷
    fetched = client.get("/api/cards/2/image")
    assert fetched.status_code == 200
    assert fetched.content == payload  # 逐字节无损
    assert world.card_image(2) == payload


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
    # 灯态默认开（issue #763），关灯才是搅乱值——reset 应把它恢复回开
    world.toolhead.light_on = False

    response = client.post("/api/reset")
    assert response.status_code == 200

    fresh = default_world()
    assert world.snapshot() == fresh.snapshot()
    # 灯态随 reset 回默认开（评审 S2：显式锁「reset 恢复灯态」维度）
    assert world.toolhead.light_on is True
    # 就地重置：世界与实体对象身份不变（引用注入不被打断）
    assert client.get("/api/snapshot").json() == fresh.snapshot()
    assert world.tray.x == pytest.approx(TRAY_DEFAULT_X)
    assert world.tray.y == pytest.approx(TRAY_DEFAULT_Y)


def test_reset_keeps_current_mount_params(rig) -> None:
    """reset 不吞运行态调参：布局回默认、安装参数保持 reset 前值（#1165）。

    #485 吞并 D 的「reset 安装参数一并还原」在此修正为「保持当前」：还原目标
    不再是本会话从未用过的内置占位（会把相机几何静默改写出图漂移），而是当前
    运行态（启动 yaml 几何/面板调参不被 reset 改写）。先经重物化改吸盘安装参数
    （引擎场景随新参数重建），POST /api/reset 后与 default_world(mount=同参数)
    构造态逐位一致。
    """
    world, client = rig
    mount = ToolheadMount(suction_rest_length=0.05, suction_mount_drop=0.01)
    world.rematerialize(mount=mount)
    assert world.toolhead.spring.rest_length == 0.05

    response = client.post("/api/reset")
    assert response.status_code == 200

    fresh = default_world(mount=mount)
    assert world.snapshot() == fresh.snapshot()
    # 安装参数保持调参值（不再回退内置占位 SUCTION_REST_LENGTH/0.0）
    assert world.toolhead.spring.rest_length == 0.05
    assert world.toolhead.spring.mount_drop == 0.01


# ---------- 场景写入独占窗口（issue #1098） ----------


def test_reset_waits_for_in_flight_motion(wait_until) -> None:
    """运动中 reset（场景级重建，走 rematerialize）：排队等运动结束再重置——
    不再在插值脚下重建场景（issue #1098；修复前 reset 无运动门立即生效，法兰
    瞬回默认位姿，插值循环继续写重建后的场景）。锁语义由
    test_motion_executor 的 exclusive_window 直测锁定，本测锁定端点接线。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=1.0)
    app = create_panel_app(world, make_capture_service(world), executor=executor)
    flange_default = world.toolhead.flange

    async def _run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            # 真实在途运动（VERY_SLOW 远目标持锁秒级，与 test_panel_mount 409 测试同手法）
            target = RobotPose(x=0.5, y=0.3, z=0.2, qw=0.0, qx=1.0, qy=0.0, qz=0.0)
            move_task = asyncio.create_task(executor.move_to(target, "VERY_SLOW"))
            await wait_until(lambda: executor.busy)
            reset_task = asyncio.create_task(ac.post("/api/reset"))
            # 等法兰实际离开默认位姿（VERY_SLOW 步进推进，显式条件等待）：法兰已动，
            # 「尚未重置」的断言才有区分度（慢机不因固定窗口余量不足而假红）
            await wait_until(lambda: world.toolhead.flange != flange_default)
            assert not reset_task.done(), "运动在途：reset 应排队等运动结束，不得立即重建"
            assert world.toolhead.flange != flange_default, "运动在途：法兰已离开默认位姿（reset 未生效）"
            executor.stop()  # 公开打断，运动让出锁
            outcome = await asyncio.wait_for(move_task, timeout=5.0)
            assert outcome.status == "stopped"
            # 注意：stop 后排队的 reset 可能先于本协程恢复执行（锁唤醒顺序），
            # 故「仍在途中」的断言必须在 stop 之前完成；此处只验 reset 最终生效
            response = await asyncio.wait_for(reset_task, timeout=5.0)
            assert response.status_code == 200
            assert world.toolhead.flange == flange_default  # reset 在运动结束后生效

    asyncio.run(_run())


# ---------- 场景锁约束随机/重置（issue #1108） ----------


def test_scene_lock_rejects_randomize_and_reset_409(rig) -> None:
    """场景锁 = 场景级重摆总闸（issue #1108）：锁定后 randomize/reset 返 409 且
    世界不被改写（与载入布局同语义——冻结场景供演练期间不得整体重摆）；解锁后恢复。"""
    world, client = rig
    client.post("/api/randomize", json={"seed": 7})  # 先摆出一个非默认布局
    snap_before = client.get("/api/snapshot").json()
    client.post("/api/scene/lock", json={"locked": True})
    assert client.post("/api/randomize", json={"seed": 99}).status_code == 409
    assert client.post("/api/reset").status_code == 409
    assert client.get("/api/snapshot").json() == snap_before  # 锁期间世界未被改写
    client.post("/api/scene/lock", json={"locked": False})
    assert client.post("/api/reset").status_code == 200


# ---------- 静态文件 ----------


def test_static_files_served(rig) -> None:
    _world, client = rig
    assert (STATIC_DIR / "index.html").is_file()
    assert (STATIC_DIR / "app.js").is_file()
    assert client.get("/").status_code == 200
    assert client.get("/app.js").status_code == 200


def test_panel_view_endpoint_and_frontend_consumes_view(rig) -> None:
    """面板内部视图端点 + 前端消费方式（issue #482 / #487 / #752）。

    GET /api/panel/view 原样透出 SimWorld.panel_view()；前端是纯渲染 + 事件回传——
    渲染消费视图 pose3d/geometry（引擎真值），不再自建平行世界模型：坐标换算
    （tableToBase/baseToTable）、z 启发式（吸嘴尖 tip_base 推导）、几何常量表已删除。
    渲染统一（issue #752）后 3D 场景构建/摆位收敛到 scene/ 模块（面板与出图页
    共用）；控制器分区（issue #872）后 app.js 收窄为启动装配（构建 scene → 建
    PanelState → 逐件 init 控制器），事件监听 → 调纯逻辑 → 摆场景对象在
    controllers/。

    issue #487 抽层后：拖拽纯逻辑（抓取偏移/#443 z 保持/submitLocal/冻结 epoch）在
    独立模块 panel_logic.js，行为防护移交 node 单测（tests/simulator/panel_js/）；本
    测试只断言模块存在且被前端（app.js / controllers/）消费，不断言纯逻辑内部文本
    （那会复刻脆性）。
    """
    world, client = rig
    response = client.get("/api/panel/view")
    assert response.status_code == 200
    # issue #457：会话态场景锁由 app 层附加到视图载荷（不放 world 层 panel_view）；
    # #795 双光源模型：环境光档/腕部光开关由 app 层附加 lighting/wrist_light 字段
    # （渲染器实例属性）；#752 PR-3：表面材质映射同例附加 materials 字段。四个 app
    # 层附加字段 pop 后，其余载荷与 panel_view() 逐字一致
    assert response.json()["scene_locked"] is False
    # #923：lighting = 完整光照定义 + active（RenderState 运行态，default 档）、
    # wrist_light = 世界真值（默认开）、materials = 激活档完整档案
    assert response.json()["lighting"]["active"] == "default"
    assert response.json()["wrist_light"] is True
    assert response.json()["materials"]["table"]["name"] == "painted_steel"
    view = dict(response.json())
    view.pop("scene_locked")
    view.pop("lighting")
    view.pop("wrist_light")
    view.pop("materials")
    assert view == world.panel_view()

    # 数据源 = sim 内部视图端点（轮询）：轮询/视图 → 面板 UI 更新在
    # controllers/observers.js（渲染消费视图载荷，geometry 取自首帧视图）
    observers_source = (STATIC_DIR / "controllers" / "observers.js").read_text(encoding="utf-8")
    assert '"/api/panel/view"' in observers_source
    # 渲染统一（issue #752）：app.js 消费 scene/ 场景模块（构建/摆位迁出本地实现）
    source = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    assert 'from "./scene/index.js"' in source
    # 任务卡贴图（refreshCardTexture）由 controllers/drag_select 消费（随机重置/
    # 载入布局后随场景刷新）
    drag_select_source = (STATIC_DIR / "controllers" / "drag_select.js").read_text(encoding="utf-8")
    assert 'from "../scene/card_texture.js"' in drag_select_source
    # 工具头绘制方向约定保留在 scene 模块（issue #456 回归防护，ADR 0018）：吸盘
    # 几何由视图 suction 段（安装点 + 轴向量 × 长度）驱动，相机盒按视图 camera 偏移
    # 摆放——曾把吸盘画到局部 -Z（基系上方）、相机盒硬编码法兰原点致不可见。方向
    # 约定的文字说明随构建处保留在 scene/entities.js（注释文本本身不断言——#1841：
    # 注释措辞无契约价值，改措辞属零行为变化不应误红；回归防护由下列视图驱动接线
    # 锁承担）。scene/ 分层（issue #752）：几何构建在 entities.js、摆位在 index.js，
    # 断言覆盖两文件拼接源
    scene_source = "\n".join(
        (STATIC_DIR / "scene" / name).read_text(encoding="utf-8") for name in ("index.js", "entities.js")
    )
    assert "view.toolhead.suction" in scene_source
    assert "addScaledVector(axis, suction.rest_length" in scene_source
    # 相机盒位置消费视图 camera 偏移（#456）：锁「视图驱动」接线，不锁局部变量名
    # 与逐字实参（#1841：cameraBox.position.set(cam.dx, cam.dy, cam.dz) 逐字断言降级）
    assert "view.toolhead.camera" in scene_source
    assert "cameraBox.position.set(" in scene_source
    # 纯逻辑分层（issue #487）：纯逻辑模块存在且被 controllers/ 相对路径 import 消费
    assert (STATIC_DIR / "panel_logic.js").is_file()
    controllers_source = "\n".join(
        (STATIC_DIR / "controllers" / name).read_text(encoding="utf-8")
        for name in (
            "observers.js",
            "drag_select.js",
            "arm_panel.js",
            "mount_panel.js",
            "render_controls.js",
            "panel_actions.js",
            "layout_panel.js",
        )
    )
    assert 'from "../panel_logic.js"' in controllers_source
    # 平行世界模型已删除（app.js + panel_state.js + controllers/ 全拼接源）：无坐标
    # 换算函数/几何常量表/z 启发式/手写四元数转欧拉——换算唯一在 panel_logic.js 纯逻辑
    # （node 单测覆盖），本断言仍为真、仍锁不变量
    frontend_source = "\n".join(
        (STATIC_DIR / name).read_text(encoding="utf-8")
        for name in (
            "app.js",
            "panel_state.js",
            "controllers/observers.js",
            "controllers/drag_select.js",
            "controllers/arm_panel.js",
            "controllers/mount_panel.js",
            "controllers/render_controls.js",
            "controllers/panel_actions.js",
            "controllers/layout_panel.js",
        )
    )
    assert "tableToBase" not in frontend_source
    assert "baseToTable" not in frontend_source
    assert "TRAY_BOARD_HALF_X" not in frontend_source
    assert "tip_base" not in frontend_source
    assert "quaternionToRpyDeg" not in frontend_source
