"""端到端冒烟主链路：真实 TCP 客户端 ↔ 仿真双服务端（机械臂 + 视觉渲染），全栈走通。

覆盖核心接缝（不依赖真机）：
- 探活复用业务连接：probe 后业务连接建立（单客户端语义下不假离线）；
- 视觉检测链路（#697 期 1 由 vm_smoke 照片池切换为渲染链路）：VmClient CAPTURE
  → vision_server 渲染当前世界 → OpenCVDetectBackend 本地检测 + 全局相机模型
  解算 → 绝对坐标米，对引擎方块真值断言（L2 只断行为与真值一致，不重复锁数学）；
- 机器人命令链路：RobotClient → RobotService → GETPOSE/MOVEJ；
- 拍照链路：CAPTURE 经业务连接取新图（渲染图落 image_dir）。

双服务端共享同一 SimWorld（default_world 按真机拍照位反推，法兰初始位姿即
标定基准）。全局相机模型经 camera_ground_truth_testkit 从仿真真值合成（含
round-trip 自检），发布进 tmp 路径 CameraModelStore 供 OpenCV 后端加载。
vm_smoke 的真照片回归角色保留在 vision 测试（#573 定案），不再进 e2e 目录。

渲染 ~430ms/帧不可压缩，运动经 time_scale=100 压缩墙钟；语音与任务编排不在
本测试范围（test_agent_flow / 期 2 任务链路覆盖）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.camera.store import CameraModelStore, PlaneArchives
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.vm.client import VmClient
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS
from simulator.net.robot_server import create_robot_server
from simulator.net.vision_server import create_vision_server
from simulator.render.renderer import PinholeRenderer
from simulator.world.entities import BLOCK_EDGE, CAMERA_DX_DEFAULT, PLATE_THICKNESS, BlockColor
from simulator.world.layout import default_world
from simulator.world.spring import FLANGE_DOWN_QUATERNION, SUCTION_REST_LENGTH
from simulator.world.world import TABLE_SURFACE_Z

# 联动共享 testkit 跨目录复用（同 calibration/vision testkit 互引先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))
from camera_ground_truth_testkit import synthesize_ground_truth_model  # noqa: E402

# 固定种子：布局/渲染噪声可复现（world 微扰流与 renderer 噪声各用独立随机源）
_SEED = 42
# 时间加速因子：运动墙钟除以它，保证单测 <5s
_TIME_SCALE = 100.0
# 插值步进频率（仿真时间轴，Hz）：默认 20 在 Windows 上每步 asyncio.wait_for 吃
# ~5ms 定时器开销、墙钟被步数放大；降为 2 不影响最终到位位姿（同 test_e2e_assembly 先例）
_STEP_HZ = 2.0

# 方块顶面平面（基坐标系 z，米）：台面 0 + 方块边长 0.03（散摆块共用）
_BLOCK_TOP_Z = TABLE_SURFACE_Z + BLOCK_EDGE
# 托盘槽色块平面（基坐标系 z，米）：槽色块画在托盘板上方 0.0005 处
_TRAY_FLOOR_Z = PLATE_THICKNESS + 0.0005

# 接触高度语义（#590）：平面高度记为「杯尖贴上该平面时的法兰 Z」=
# 平面基坐标 z + 弹簧静止长（杯尖 = 法兰 − SUCTION_REST_LENGTH）
_BLOCK_TOP_TOUCH_Z = _BLOCK_TOP_Z + SUCTION_REST_LENGTH
_TRAY_FLOOR_TOUCH_Z = _TRAY_FLOOR_Z + SUCTION_REST_LENGTH
_TABLE_TOUCH_Z = TABLE_SURFACE_Z + SUCTION_REST_LENGTH

# 检测观察悬停高度（基坐标系 z，米）：视野半宽 ≈0.21m——单块正对拍照下其余
# 色块/任务卡不出画面，托盘槽色（同色干扰源）不入画
_OBSERVE_Z = 0.4

# 检测结果与引擎真值的容差（米）：渲染噪声 ±2px 级 + 检测边界，设计文档期 1
# 口径 ≤10mm 起步（#697 Q2）；角度容差（度）同噪声量级
_POS_TOLERANCE_M = 0.01
_ANGLE_TOLERANCE_DEG = 5.0
# 估高系统性偏差容差（米）：渲染掩码含侧面色带 → 单目估高偏高 4~7mm 量级
# （test_e2e_assembly 同口径实测），容差放宽到 15mm
_Z_TOLERANCE_M = 0.015


def _down_pose(x: float, y: float, z: float) -> RobotPose:
    """法兰朝下工作姿态位姿（docs/design/coordinate-system.md §1）。"""
    return RobotPose(x=x, y=y, z=z, qw=FLANGE_DOWN_QUATERNION[0], qx=FLANGE_DOWN_QUATERNION[1],
                     qy=FLANGE_DOWN_QUATERNION[2], qz=FLANGE_DOWN_QUATERNION[3])


@pytest_asyncio.fixture
async def stack(tmp_path):
    """真实全栈：仿真机械臂 + 视觉 TCP 双服务（共享同一世界）+ 相机模型真值 fixture
    + 真实客户端/OpenCV 检测后端。"""
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    colors_dir = tmp_path / "colors"

    world = default_world(seed=_SEED)
    renderer = PinholeRenderer(seed=_SEED)
    arm_server = create_robot_server(world, "127.0.0.1", 0, time_scale=_TIME_SCALE, step_hz=_STEP_HZ)
    vision_server = create_vision_server(world, renderer, image_dir, "127.0.0.1", 0)
    await arm_server.start()
    await vision_server.start()

    # 相机模型真值 fixture：default_world 法兰初始位姿（真机拍照位反推）为标定
    # 基准，锚定面 = 方块顶面；合成内部带 round-trip 自检并复位法兰到基准位姿
    capture_home = world.toolhead.flange
    model = synthesize_ground_truth_model(
        world, capture_home, plane_z=_BLOCK_TOP_Z, anchor_touch_z=_BLOCK_TOP_TOUCH_Z
    )
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(
        model,
        plane_archives=PlaneArchives(
            slot_floor_touch_z=_TRAY_FLOOR_TOUCH_Z,
            table_touch_z=_TABLE_TOUCH_Z,
        ),
    )

    # 检测后端由下方显式 OpenCVDetectBackend.load_all 装配（config.vision_backend
    # 在测试中零消费——非配置驱动，故不设该字段，避免误导读者）
    config = AppConfig(_env_file=None)
    vm_client = VmClient("127.0.0.1", vision_server.port, timeout=5.0, image_dir=str(image_dir))
    robot_client = RobotClient("127.0.0.1", arm_server.port, timeout=5.0)
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=str(image_dir),
        vm_client=vm_client,
        color_profiles=ColorProfileStore(base_dir=str(colors_dir)),
    )
    waypoints = WaypointManager(file_path=str(tmp_path / "waypoints.json"))

    yield {
        "config": config,
        "vm_client": vm_client,
        "robot_client": robot_client,
        "vision": backend,
        "robot_service": RobotService(robot_client, waypoints, config),
        "world": world,
        "image_dir": image_dir,
        "capture_home": capture_home,
    }

    await vm_client.disconnect()
    await robot_client.disconnect()
    await vision_server.close()
    await arm_server.close()


class TestProbeReusesBusinessConnection:
    """探活复用业务连接（红徽标 bug 修复的 E2E 验证）。"""

    @pytest.mark.asyncio
    async def test_robot_probe_establishes_business_connection(self, stack):
        assert stack["robot_client"].is_connected is False
        assert await stack["robot_client"].probe() is True
        assert stack["robot_client"].is_connected is True
        # 探活建立的即业务连接：后续业务命令走同一连接正常服役
        assert await stack["robot_client"].grip() is True

    @pytest.mark.asyncio
    async def test_vision_probe_then_business_same_connection(self, stack):
        assert await stack["vm_client"].probe() is True
        assert stack["vm_client"].is_connected is True
        # 探活后业务拍照仍走同一连接：CAPTURE 渲染当前世界并正常返回新图
        # （vision_server 不实现 VM 颜色命令，业务视觉一律走 CAPTURE→OpenCV 链路）
        path = await stack["vm_client"].capture_task_card()
        assert path
        assert Path(path).name.startswith("00_")


class TestVisionChainAbsoluteCoords:
    @pytest.mark.asyncio
    async def test_detect_matches_engine_ground_truth(self, stack):
        world = stack["world"]
        # 检测目标取 BLUE：默认布局里距基座最近（工作半径内可预偏到位），单色画面干净
        block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
        block_x, block_y = world.table_to_base(block.x, block.y)

        # 移动到该块正上方观察位：法兰 X 预偏 −相机安装偏移使光心正对目标，
        # 避免偏轴侧面色带破坏「实心正方形」检测约束（同 test_e2e_assembly 口径）
        assert await stack["robot_service"].move_to(
            _down_pose(block_x - CAMERA_DX_DEFAULT, block_y, _OBSERVE_Z)
        )
        capture_pose = await stack["robot_service"].get_pose()

        objects: list[VisionObject] = await stack["vision"].detect("BLUE", SOURCE_AREA_OBS, capture_pose)
        assert len(objects) == 1  # 默认布局每色一块；托盘槽色不入画面
        obj = objects[0]
        # 绝对坐标对引擎真值（世界局部系 → 基系）
        assert obj.x == pytest.approx(block_x, abs=_POS_TOLERANCE_M)
        assert obj.y == pytest.approx(block_y, abs=_POS_TOLERANCE_M)
        # z = 块顶接触高度（单目估高，见 _Z_TOLERANCE_M 注释）
        assert obj.z == pytest.approx(_BLOCK_TOP_TOUCH_Z, abs=_Z_TOLERANCE_M)
        # 朝向对引擎真值 yaw 折叠后的规范角（obj.angle 为 canonical 角 [-45°,45°)；
        # 用生产 wrap_yaw_deviation_deg 折叠真值再断言，消除布局把 BLUE yaw 改到
        # 规范区间外的脆性耦合）
        assert obj.angle == pytest.approx(
            wrap_yaw_deviation_deg(math.degrees(block.yaw)), abs=_ANGLE_TOLERANCE_DEG
        )
        assert obj.capture_pose is capture_pose


class TestRobotChain:
    @pytest.mark.asyncio
    async def test_get_pose_and_move(self, stack):
        svc = stack["robot_service"]
        flange = stack["world"].toolhead.flange
        pose = await svc.get_pose()
        assert pose.x == pytest.approx(flange.x)  # 仿真世界默认法兰位姿
        assert await svc.move_to(RobotPose(x=0.35, y=-0.1, z=0.2, qw=1.0)) is True


class TestCaptureChain:
    @pytest.mark.asyncio
    async def test_capture_writes_new_image(self, stack):
        path = await stack["vm_client"].capture_task_card()
        assert path
        assert Path(path).name.startswith("00_")
        assert Path(path).exists()  # 渲染图真实落盘
