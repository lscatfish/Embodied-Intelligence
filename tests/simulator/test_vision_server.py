"""仿真视觉 TCP 服务端测试（issue #406）。

全部用**真实 VmClient**（src/embodied_agent/vision/vm_client.py，不改一行）直连
127.0.0.1 临时端口跑通：PING 探活 → CAPTURE 出真渲染图（真机 00_*.jpeg 命名）
→ 滚动保留上限 → 非法命令/故障注入。集成验证用**真实 DetectionService** 与
**真实 VisionService + OpenCVDetectBackend**（detect_blocks 全链路：标定层由仿真
世界 ground truth 的像素↔世界点对生成），断言从合成图真检出方块并解算基坐标。

图片 fixture 全部由渲染器/cv2 现场生成，不依赖 data/ 目录。单测试 <5s。
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import replace

import cv2
import numpy as np
import pytest
import pytest_asyncio
from sim_testkit_data import SOURCE_AREA_OBS

from embodied_agent.calibration.camera_model_store import CameraModelStore, PlaneArchives
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.camera_model import GlobalCameraModel, SweepTier
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.protocol import VmProtocolError
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm_client import VmClient
from robot_protocol.pose import RobotPose
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera
from simulator.render.renderer import PinholeRenderer
from simulator.world.entities import CAMERA_DX_DEFAULT, BlockColor
from simulator.world.layout import default_world
from simulator.world.spring import SUCTION_REST_LENGTH
from simulator.world.world import TABLE_SURFACE_Z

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
    """默认布局世界 + 渲染器 + 仿真视觉服务 + 已连接的真实 VmClient（共享 image_dir）。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(world, PinholeRenderer(seed=7), image_dir, "127.0.0.1", 0) as server:
        client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
        yield world, server, client, image_dir
        await client.close()


async def _raw_command(port: int, line: str) -> str:
    """裸 socket 发一行命令（CRLF 结尾）读一行响应（覆盖 client 没有方法的非法输入）。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write((line + "\r\n").encode("ascii"))
        await writer.drain()
        return (await reader.readline()).decode("ascii").rstrip("\r\n")
    finally:
        writer.close()


# ---------- 探活与 CAPTURE ----------


@pytest.mark.asyncio
async def test_ping_probe_online(rig):
    """PING 探活：真机无 PING 命令，非空 ERROR 回执即在线（VmClient.probe 约定）。"""
    _, _, client, _ = rig
    assert await client.probe()
    assert client.is_connected


@pytest.mark.asyncio
async def test_capture_writes_real_named_image(rig):
    """CAPTURE 成功回执 + image_dir 出现真机命名 00_*.jpeg，可解码且尺寸为相机分辨率。"""
    _, _, client, image_dir = rig
    path = await client.capture_task_card()
    assert path.startswith(str(image_dir))
    assert path.split("\\")[-1].split("/")[-1].startswith("00_") and path.endswith(".jpeg")
    image = cv2.imread(path)
    assert image is not None and image.shape == (2048, 3072, 3)


@pytest.mark.asyncio
async def test_capture_uses_current_flange_pose(rig):
    """CAPTURE 按当前法兰位姿出图：红块正上方与回家位两帧内容显著不同。"""
    world, _, client, _ = rig
    _hover_over_red(world)
    overhead = cv2.imread(await client.capture_task_card())
    world.move_flange(_down_pose(-0.502, -0.018, 0.588))  # default_world 初始拍照位
    home = cv2.imread(await client.capture_task_card())
    assert float(np.mean(np.abs(overhead.astype(np.int16) - home.astype(np.int16)))) > 1.0


@pytest.mark.asyncio
async def test_capture_rolling_retention(tmp_path):
    """目录管理对齐真机：连续 CAPTURE 超出保存上限时删最旧，保留最新 max_images 张。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(world, PinholeRenderer(seed=7), image_dir, "127.0.0.1", 0, max_images=5) as server:
        for _ in range(8):
            assert await _raw_command(server.port, "CAPTURE") == "SUCCESS;0;CAPTURE;"
    images = sorted(image_dir.glob("00_*.jpeg"))
    assert len(images) == 5
    # 保留的是最新 5 张（文件名为时间戳，字典序即时间序）
    assert images[-1].name > images[0].name


# ---------- 非法命令与故障注入 ----------


@pytest.mark.asyncio
async def test_unknown_command_error_format(rig):
    """非法命令一律 ERROR;0;<CMD>;——含 VM BRANCH 颜色协议命令（本服务不实现）。"""
    _, server, _, _ = rig
    assert await _raw_command(server.port, "FOO") == "ERROR;0;FOO;"
    assert await _raw_command(server.port, "RED") == "ERROR;0;RED;"
    assert await _raw_command(server.port, "PING") == "ERROR;0;PING;"
    assert await _raw_command(server.port, "") == "ERROR;0;EMPTY;"


@pytest.mark.asyncio
async def test_capture_fail_injection(tmp_path):
    """故障注入：capture_fail=True 时 CAPTURE 不写图、回 FAILED，VmClient 抛 VmProtocolError。"""
    world = default_world(seed=42)
    image_dir = tmp_path / "images"
    async with create_vision_server(
        world, PinholeRenderer(seed=7), image_dir, "127.0.0.1", 0, capture_fail=True
    ) as server:
        assert await _raw_command(server.port, "CAPTURE") == "FAILED;0;CAPTURE;"
        client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
        with pytest.raises(VmProtocolError, match="FAILED"):
            await client.capture_task_card()
        await client.close()
    assert not list(image_dir.glob("00_*.jpeg"))


# ---------- 集成：真实检测管线从合成图检出方块 ----------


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
    """detect_blocks 全链路（本 ticket 验收核心）：真实 VisionService + OpenCVDetectBackend
    不经修改直连本服务——CAPTURE 出图 → HSV 检测 → 全局相机模型解算基坐标。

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
