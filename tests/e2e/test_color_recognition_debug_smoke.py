"""颜色识别调试主链路：真实客户端/服务对象 ↔ 外部 AUBO/VM 冒烟服务。"""

from __future__ import annotations

import json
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
from embodied_agent.calibration.homography_catalog import (  # noqa: E402
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_TRAY_FLOOR,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.client import RobotClient  # noqa: E402
from embodied_agent.robot.pose import RobotPose  # noqa: E402
from embodied_agent.robot.service import RobotService  # noqa: E402
from embodied_agent.robot.waypoint import WaypointManager  # noqa: E402
from embodied_agent.transform.coordinate import CoordinateTransform  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402
from embodied_agent.vision.service import VisionService, WorldState  # noqa: E402
from embodied_agent.vision.vm_client import VmClient  # noqa: E402


def _jpeg(image) -> bytes:
    ok, encoded = cv2.imencode(".jpeg", image)
    assert ok
    return encoded.tobytes()


@pytest.mark.asyncio
async def test_two_step_debug_session_runs_through_external_smoke_services(tmp_path):
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    smoke_images = _ROOT / "tests" / "data" / "pack4_task2" / "photos"
    source = cv2.imread(str(smoke_images / "00_20260801113935517.jpg"))
    target = cv2.imread(str(smoke_images / "00_20260801114021094.jpg"))
    # 真实歧义照片：RED 物块已放到托盘上，画面中同时存在 2 个 RED 检出
    ambiguity = cv2.imread(str(smoke_images / "00_20260801114208105.jpg"))
    assert source is not None and target is not None and ambiguity is not None
    blank = np.full_like(target, 245)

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
    # 录制矩阵通过生产 HomographyCatalog 发布为 schema v2 测试层；生产运行时不兼容旧层。
    legacy_homography = _ROOT / "tests" / "data" / "pack4_task2" / "calibration" / "homography"
    homo_dir = tmp_path / "homography"
    catalog = HomographyCatalog(homo_dir)
    poses = {
        "source_area_obs": RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0),
        "target_area_obs": RobotPose(x=0.3, y=0.2, z=0.15, qw=1.0),
    }
    for relative, purpose in (
        (Path("source_area_obs/01.json"), None),
        (Path("target_area_obs/tray_floor/01.json"), PURPOSE_TRAY_FLOOR),
        (Path("target_area_obs/tray_block_top/01.json"), PURPOSE_TRAY_BLOCK_TOP),
    ):
        data = json.loads((legacy_homography / relative).read_text(encoding="utf-8"))
        waypoint = data["waypoint"]
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope(waypoint, purpose), data["layer"]),
                HomographyModel.from_matrix(
                    np.asarray(data["matrix"], dtype=np.float64),
                    reprojection_error=data["reprojection_error_px"],
                    point_count=data["point_count"],
                ),
                anchor_z=data["anchor_z"],
                calibration_pose=poses[waypoint],
            )
        )
    backend = OpenCVDetectBackend.load_all(
        base_dir=homo_dir,
        image_dir=str(image_dir),
        vm_client=vm_client,
        color_profiles=ColorProfileStore(base_dir=_ROOT / "tests" / "data" / "pack4_task2" / "calibration" / "colors"),
    )
    world = WorldState()
    ctx = AgentContext(
        config=config,
        speech=object(),
        vision=VisionService(vm_client, backend, world),
        robot=robot,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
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
        selected = [c for c in candidates if c["selected"]]
        assert len(selected) == 1
        assert any(not c["selected"] for c in candidates)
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
