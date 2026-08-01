"""颜色识别调试主链路：真实客户端/服务对象 ↔ 外部 AUBO/VM 冒烟服务。"""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")
import numpy as np  # noqa: E402

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "tools"))

from aubo_smoke_server.server import start_tcp_server  # noqa: E402
from aubo_smoke_server.state import ArmState  # noqa: E402
from vm_smoke_server.scene import Scene  # noqa: E402
from vm_smoke_server.server import VmSmokeServer  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.robot.client import RobotClient  # noqa: E402
from embodied_agent.robot.pose import RobotPose  # noqa: E402
from embodied_agent.robot.service import RobotService  # noqa: E402
from embodied_agent.robot.waypoint import WaypointManager  # noqa: E402
from embodied_agent.transform.coordinate import CoordinateTransform  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.service import VisionService, WorldState  # noqa: E402
from embodied_agent.vision.vm_client import VmClient  # noqa: E402


def _jpeg(image) -> bytes:
    ok, encoded = cv2.imencode(".jpeg", image)
    assert ok
    return encoded.tobytes()


def _ambiguity_image(initial, moved):
    """把实拍红块像素放到初始黄托盘上，同时保留初始红托盘。"""
    hsv = cv2.cvtColor(moved, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array([0, 90, 70]), np.array([12, 255, 255]))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contour = max(contours, key=cv2.contourArea)
    x, y, width, height = cv2.boundingRect(contour)
    patch = moved[y : y + height, x : x + width]
    patch_mask = mask[y : y + height, x : x + width]

    result = initial.copy()
    # testing-data/01 原始分辨率下，默认颜色档案检出的黄托盘中心约为 (1025, 867)。
    left = 1025 - width // 2
    top = 867 - height // 2
    roi = result[top : top + height, left : left + width]
    cv2.copyTo(patch, patch_mask, roi)
    return result


@pytest.mark.asyncio
async def test_two_step_debug_session_runs_through_external_smoke_services(tmp_path):
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    smoke_images = _ROOT / "tools" / "vm_smoke_server" / "data" / "smoke_images" / "testing-data" / "01"
    source = cv2.imread(str(smoke_images / "source" / "1_2.jpg"))
    target = cv2.imread(str(smoke_images / "target" / "1_3.jpg"))
    moved = cv2.imread(str(smoke_images / "target" / "1_9.jpg"))
    assert source is not None and target is not None and moved is not None
    blank = np.full_like(target, 245)
    ambiguity = _ambiguity_image(target, moved)

    vm_server = VmSmokeServer(
        ("127.0.0.1", 0),
        Scene({}),
        "block",
        image_dir=str(image_dir),
        backend="opencv",
    )
    # 自定义回放池按 issue #188 新 CAPTURE 事件序排布：每步 [托盘照, 物块照, 复测照]；
    # 复测空检出双帧确认（issue #193）：每步复测拍两帧，确认照（静态场景）各喂两次
    for name, image in (
        ("01_target_yellow.jpeg", target),
        ("02_source_red.jpeg", source),
        ("03_confirm_yellow.jpeg", blank),
        ("04_confirm_yellow_retry.jpeg", blank),
        ("05_target_red_ambiguity.jpeg", ambiguity),
        ("06_source_green.jpeg", source),
        ("07_confirm_red.jpeg", blank),
        ("08_confirm_red_retry.jpeg", blank),
    ):
        vm_server.stage_image(name, _jpeg(image))
    vm_server.commit_custom_pool()
    vm_thread = threading.Thread(target=vm_server.serve_forever, daemon=True)
    vm_thread.start()

    arm_state = ArmState()
    arm_server = await start_tcp_server(arm_state, "127.0.0.1", 0)
    robot_port = arm_server.sockets[0].getsockname()[1]
    vm_port = vm_server.server_address[1]

    config = AppConfig(_env_file=None)
    config.vision_backend = "opencv"
    config.image_dir = str(image_dir)
    config.capture_positions = 1
    transform = CoordinateTransform(config)
    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    waypoints.set("source_area_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("target_area_obs", RobotPose(x=0.3, y=0.2, z=0.15, qw=1.0))
    robot_client = RobotClient("127.0.0.1", robot_port, timeout=5.0)
    vm_client = VmClient("127.0.0.1", vm_port, timeout=5.0, image_dir=str(image_dir))
    robot = RobotService(robot_client, waypoints, config, transform)
    # 标定数据物化到 tmp（issue #159 用途文件夹隔离）：真实数据复制后，若 tray_floor
    # 文件夹缺失则从 tray_block_top 复制一份——冒烟合成场景两层几何一致（不区分槽底/块顶
    # 高度），业务链路要验证的是"按用途文件夹取层"，不是两层的高度差。
    import shutil

    homo_src = _ROOT / "data" / "calibration" / "homography"
    homo_dir = tmp_path / "homography"
    shutil.copytree(homo_src, homo_dir)
    floor_dir = homo_dir / "target_area_obs" / "tray_floor"
    top_dir = homo_dir / "target_area_obs" / "tray_block_top"
    if not floor_dir.is_dir() and top_dir.is_dir():
        shutil.copytree(top_dir, floor_dir)
    backend = OpenCVDetectBackend.load_all(
        base_dir=homo_dir,
        image_dir=str(image_dir),
        vm_client=vm_client,
        color_profiles=ColorProfileStore(base_dir=_ROOT / "data" / "calibration" / "colors"),
    )
    world = WorldState()
    ctx = AgentContext(
        config=config,
        speech=object(),
        vision=VisionService(vm_client, backend, world),
        robot=robot,
        ai=object(),
        world=world,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
    )
    orchestrator = AgentOrchestrator(ctx)

    try:
        created = await orchestrator.create_color_recognition_debug_session(
            [
                {"block_color": "红", "target_color": "黄"},
                {"block_color": "绿", "target_color": "红"},
            ],
            scene_reset_confirmed=True,
        )
        assert created["state"] == "ready"
        first = await orchestrator.run_next_color_recognition_debug_step()
        assert first["state"] == "ready", first
        completed = await orchestrator.run_next_color_recognition_debug_step()
        assert completed["state"] == "completed"
        candidates = completed["steps"][1]["result"]["tray_selection"]["candidates"]
        assert len(candidates) >= 2
        assert any(candidate["excluded"] and candidate["reason"] == "near_placed_object" for candidate in candidates)
        assert any(candidate["selected"] for candidate in candidates)
        assert arm_state.connection_count == 1
        assert vm_server.custom_pool_state()["exhausted"] is True
    finally:
        await vm_client.disconnect()
        await robot_client.disconnect()
        arm_server.close()
        await arm_server.wait_closed()
        vm_server.shutdown()
        vm_server.server_close()
        vm_thread.join(timeout=2)
