"""端到端冒烟主链路：真实 TCP 客户端 ↔ 两个冒烟服务（编程式拉起），全栈走通。

覆盖批次①重构的核心接缝（不依赖真机）：
- 探活复用业务连接：probe 后业务连接建立且仅占一个连接槽（单客户端语义下不假离线）；
- 视觉检测链路：VmClient → VmDetectAdapter → 绝对坐标米；
- 机器人命令链路：RobotClient → RobotService → GETPOSE/MOVEJ；
- 拍照链路：CAPTURE 经业务连接取新图。

语音用 mock（不进真实 ASR/TTS，避免 GPU 模型依赖）；任务编排层由 test_agent_flow 覆盖。
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from aubo_smoke_server.server import start_tcp_server
from aubo_smoke_server.state import ArmState

from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.vm_adapter import VmDetectAdapter
from embodied_agent.vision.vm_client import VmClient

# vm_smoke_server 经 importlib 加载（同 test_vm_client 模式）
_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[2] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)


class _VmHandle:
    def __init__(self, server, thread):
        self.server = server
        self.thread = thread
        self.port = server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def _start_vm(region, image_dir):
    server = smoke.VmSmokeServer(("127.0.0.1", 0), smoke.Scene({}), region, image_dir=image_dir)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return _VmHandle(server, thread)


@pytest_asyncio.fixture
async def stack(tmp_path):
    """真实全栈：VM 冒烟（线程）+ AUBO 冒烟（asyncio）+ 真实客户端/服务。"""
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    vm_handle = _start_vm("block", str(image_dir))

    arm_state = ArmState()
    arm_server = await start_tcp_server(arm_state, "127.0.0.1", 0)
    robot_port = arm_server.sockets[0].getsockname()[1]

    config = AppConfig(_env_file=None)
    vm_client = VmClient("127.0.0.1", vm_handle.port, timeout=3.0, image_dir=str(image_dir))
    robot_client = RobotClient("127.0.0.1", robot_port, timeout=5.0)
    transform = CoordinateTransform(config)
    waypoints = WaypointManager(file_path=str(tmp_path / "waypoints.json"))

    yield {
        "config": config,
        "vm_client": vm_client,
        "robot_client": robot_client,
        "transform": transform,
        "vision": VmDetectAdapter(vm_client, transform),
        "robot_service": RobotService(robot_client, waypoints, config, transform),
        "arm_state": arm_state,
        "image_dir": image_dir,
    }

    await vm_client.disconnect()
    await robot_client.disconnect()
    arm_server.close()
    vm_handle.stop()


class TestProbeReusesBusinessConnection:
    """探活复用业务连接（红徽标 bug 修复的 E2E 验证）。"""

    @pytest.mark.asyncio
    async def test_robot_probe_establishes_single_connection(self, stack):
        assert stack["robot_client"].is_connected is False
        assert await stack["robot_client"].probe() is True
        assert stack["robot_client"].is_connected is True
        assert stack["arm_state"].connection_count == 1  # 仅一个连接，无独立探活连接

    @pytest.mark.asyncio
    async def test_vision_probe_then_business_same_connection(self, stack):
        assert await stack["vm_client"].probe() is True
        assert stack["vm_client"].is_connected is True
        # 探活后业务检测仍走同一连接、正常返回
        result = await stack["vm_client"].detect_objects("RED")
        assert result.command == "RED"


class TestVisionChainAbsoluteCoords:
    @pytest.mark.asyncio
    async def test_detect_returns_absolute_meters(self, stack):
        pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)
        objects = await stack["vision"].detect("RED", "source_area_obs", pose)
        assert len(objects) >= 1
        obj = objects[0]
        # 绝对坐标 = 拍照位 + 相机偏移（米），落在合理工作区
        assert -2.0 < obj.x < 2.0
        assert -2.0 < obj.y < 2.0
        assert obj.z == pytest.approx(stack["config"].work_z)
        assert obj.capture_pose is pose


class TestRobotChain:
    @pytest.mark.asyncio
    async def test_get_pose_and_move(self, stack):
        svc = stack["robot_service"]
        pose = await svc.get_pose()
        assert pose.x == pytest.approx(0.3)  # ArmState 默认位姿
        assert await svc.move_to(RobotPose(x=0.35, y=-0.1, z=0.2, qw=1.0)) is True


class TestCaptureChain:
    @pytest.mark.asyncio
    async def test_capture_writes_new_image(self, stack):
        path = await stack["vm_client"].capture_task_card()
        assert path
        assert Path(path).name.startswith("00_")
