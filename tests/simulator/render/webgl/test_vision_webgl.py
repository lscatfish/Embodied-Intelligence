"""仿真视觉 TCP 服务端 + WebGL 渲染链路回归（issue #406 / #752）。

原 test_vision_server.py 中依赖真实渲染内容的用例迁入本文件（协议层测试留在
test_vision_server.py，用 FakeJpegRenderer）：WebGL 渲染统一后，CAPTURE 出图与
检测输入源 = WebGlRenderer（headless Edge 出图）——「capture_filename/落盘经
vision_server 既有链路回归」在真实 WebGL 渲染下锁定：

- CAPTURE 按当前法兰位姿出图（两帧内容随位姿显著不同）；
- 真实 DetectionService（HSV 检测）对 CAPTURE 落盘合成图检出红块，中心在画面中央；
- detect_blocks 全链路（真实 VisionService + OpenCVDetectBackend + 全局相机模型，
  不经修改直连本服务）：CAPTURE 出图 → HSV 检测 → 解算基坐标。

无浏览器/GPU 环境 skipif（见 tests/AGENTS.md 登记）。测试基建：面板服务托管出图页
（render_testkit.start_panel_server），WebGlRenderer.page_url 指向它。
"""

from __future__ import annotations

import math
from dataclasses import replace

import cv2
import numpy as np
import pytest
import pytest_asyncio
from render_testkit import start_panel_server, stop_panel_server, webgl_available
from sim_testkit_data import SOURCE_AREA_OBS

from embodied_agent.camera.model import GlobalCameraModel, SweepTier
from embodied_agent.camera.store import CameraModelStore, PlaneArchives
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.client import VmClient
from robot_protocol.pose import RobotPose
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera
from simulator.render.webgl.renderer import WebGlRenderer
from simulator.world.entities import CAMERA_DX_DEFAULT, BlockColor
from simulator.world.layout import default_world
from simulator.world.spring import SUCTION_REST_LENGTH
from simulator.world.world import TABLE_SURFACE_Z

pytestmark = pytest.mark.skipif(
    not webgl_available(),
    reason="WebGL 出图需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)

# 法兰朝下工作姿态（docs/design/coordinate-system.md §1）
_DOWN = (0.0, 1.0, 0.0, 0.0)
# 拍照悬停高度：相机正对红块上方 0.35m。红块在远侧 x=-0.702，相机带默认偏移
# （法兰预偏 −0.10 后法兰到基座距离 0.883，逼近工作半径上限 0.8865——z 不能再高）；
# 视野半宽 ≈0.20m 只罩住来源区局部（同色槽心距 0.295m 不进画面）。
_CAPTURE_Z = 0.35
# 方块顶面接触高度（#590）：杯尖贴上顶面时的法兰 Z = 台面 0 + 方块边长 0.03 + 弹簧静止长 0.06
_ANCHOR_Z = TABLE_SURFACE_Z + 0.03 + SUCTION_REST_LENGTH
# 台面接触高度（本场景无托盘存档需求，占位值取台面）
_TABLE_TOUCH_Z = TABLE_SURFACE_Z + SUCTION_REST_LENGTH


def _down_pose(x: float, y: float, z: float) -> RobotPose:
    return RobotPose(x=x, y=y, z=z, qw=_DOWN[0], qx=_DOWN[1], qy=_DOWN[2], qz=_DOWN[3])


def _hover_over_red(world) -> RobotPose:
    """把法兰移到"相机光心正对红块"的拍照位（直接写世界，等价机械臂已运动到位）。

    相机带默认安装偏移（dx=CAMERA_DX_DEFAULT，dy=0；ADR 0018）：法兰朝下 yaw=0 时
    光心 = 法兰 + (dx, 0, 0)，故法兰 X 需预偏 −dx 才让相机正对目标——与真实系统
    带偏移相机时的观察位选择一致。
    """
    red = next(block for block in world.blocks if block.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    pose = _down_pose(bx - CAMERA_DX_DEFAULT, by, _CAPTURE_Z)
    world.move_flange(pose)
    return pose


@pytest_asyncio.fixture
async def rig(tmp_path):
    """默认布局世界 + 面板服务 + WebGL 渲染器 + 仿真视觉服务 + 已连接的真实 VmClient。"""
    world = default_world(seed=42)
    panel_url, panel_task, panel_server = await start_panel_server(world)
    renderer = WebGlRenderer(camera=VirtualCamera(), page_url=lambda: panel_url + "/capture.html")
    image_dir = tmp_path / "images"
    try:
        async with create_vision_server(world, renderer, image_dir, "127.0.0.1", 0) as server:
            client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
            yield world, server, client, image_dir
            await client.close()
    finally:
        renderer.close()
        await stop_panel_server(panel_task, panel_server)


@pytest.mark.asyncio
async def test_capture_uses_current_flange_pose(rig):
    """CAPTURE 按当前法兰位姿出图：红块正上方与回家位两帧内容显著不同（WebGL 渲染）。"""
    world, _, client, _ = rig
    _hover_over_red(world)
    overhead = cv2.imread(await client.capture_task_card())
    world.move_flange(_down_pose(-0.502, -0.018, 0.588))  # default_world 初始拍照位
    home = cv2.imread(await client.capture_task_card())
    assert float(np.mean(np.abs(overhead.astype(np.int16) - home.astype(np.int16)))) > 1.0


@pytest.mark.asyncio
async def test_detection_service_finds_block_in_capture(rig):
    """真实 DetectionService（HSV 检测）对 CAPTURE 落盘的合成图检出红块，中心在画面中央。"""
    world, _, client, _ = rig
    _hover_over_red(world)
    image = cv2.imread(await client.capture_task_card())
    detections, status = DetectionService().detect(image, "红", policy=SearchPolicy.DEFAULT_ONLY)
    assert status == "default"
    assert len(detections) == 1
    det = detections[0]
    assert det["center_u"] == pytest.approx(1536.0, abs=5.0)
    assert det["center_v"] == pytest.approx(1024.0, abs=5.0)


@pytest.mark.asyncio
async def test_vision_service_detect_blocks_full_chain(rig, tmp_path):
    """detect_blocks 全链路：真实 VisionService + OpenCVDetectBackend 不经修改直连
    本服务——CAPTURE 出图 → HSV 检测 → 全局相机模型解算基坐标（WebGL 渲染输入源）。

    全局相机模型由仿真世界 ground truth 生成：方块顶面平面（z=0.03）上 3×3 网格点
    在三档法兰高度（标准 +5cm/+10cm）下经 VirtualCamera 投影得像素，与基坐标真值
    （mm）配对喂 GlobalCameraModel.calibrate（生产求解原样调用，非复刻检测数学）。
    """
    world, _, client, image_dir = rig
    capture_pose = _hover_over_red(world)
    red = next(block for block in world.blocks if block.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)

    camera = VirtualCamera()
    plane_z = TABLE_SURFACE_Z + red.edge
    # 标定档位生成在基座近处：全局相机模型只取向与高度关系（XY 平移不变），
    # 而红块远侧上方 +10cm 会超工作半径（#406 实测 0.883 已逼近 0.8865 上限）。
    reference_pose = _down_pose(0.30, 0.0, _CAPTURE_Z)
    tiers = []
    for raise_m in (0.0, 0.05, 0.10):
        tier_pose = replace(reference_pose, z=_CAPTURE_Z + raise_m)
        world.move_flange(tier_pose)
        view = camera.view_from_toolhead(world.toolhead)
        cx, cy = view.center[0], view.center[1]
        pairs = tuple(
            (
                camera.project(view, (cx + dx, cy + dy, plane_z)),
                ((cx + dx) * 1000.0, (cy + dy) * 1000.0),
            )
            for dx in (-0.1, 0.0, 0.1)
            for dy in (-0.1, 0.0, 0.1)
        )
        tiers.append(SweepTier(flange_z=tier_pose.z, point_pairs=pairs))
    world.move_flange(capture_pose)
    model = GlobalCameraModel.calibrate(
        tiers,
        reference_pose=reference_pose,
        anchor_touch_z=_ANCHOR_Z,
        focal_px=camera.fx,
        image_size=(camera.width, camera.height),
    )
    assert model.quality.reprojection_error_px < 0.05  # 合成针孔场景：几何精确恢复

    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(
        model,
        plane_archives=PlaneArchives(slot_floor_touch_z=_TABLE_TOUCH_Z, table_touch_z=_TABLE_TOUCH_Z),
    )
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=str(image_dir),
        vm_client=client,
        color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
    )
    service = VisionService(client, backend)

    blocks = await service.detect_blocks("红", capture_pose, waypoint=SOURCE_AREA_OBS)
    assert len(blocks) == 1
    block = blocks[0]
    assert block.color == "红"
    assert block.x == pytest.approx(bx, abs=0.005)
    assert block.y == pytest.approx(by, abs=0.005)
    # z 为该检测当帧单目估出的方块顶面接触高度。HSV 掩码含方块侧面色带 →
    # 尺寸被高估 → 估计只会往「偏早停」方向偏（估计 ≥ 真值且被 8mm 界住）。
    assert _ANCHOR_Z <= block.z <= _ANCHOR_Z + 0.008
    # 红块 yaw=0、工作台 yaw=0：世界系规范角 ≈ 0（正方形折叠到 [-45,45)）
    assert math.isclose(block.angle, 0.0, abs_tol=2.0)
