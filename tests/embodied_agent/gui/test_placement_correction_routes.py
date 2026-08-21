"""放置校正 REST 会话接缝：真实服务、真实目录，仅替换硬件边界。"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import publish_synthetic_model  # noqa: E402

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import (  # noqa: E402
    placement_jog,
    placement_settings,
    placement_start,
    sample_activation,
)

from embodied_agent.calibration.camera_model_store import CameraModelStore  # noqa: E402
from embodied_agent.calibration.placement import PlacementCorrectionStore  # noqa: E402
from embodied_agent.calibration.placement_session import PlacementCorrectionService  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.gui.api.placement_correction import create_placement_correction_router  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.placement_math import PickTarget  # noqa: E402
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS  # noqa: E402
from embodied_agent.vision.models import BlockObject, TrayObject  # noqa: E402
from embodied_agent.vision.service import VisionSelectionResult  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402


def _camera_model_store(root) -> CameraModelStore:
    """合成模型经 testkit 发布到 CameraModelStore（#590 全局模型单指纹）。"""
    store = CameraModelStore(root / "camera_model.json")
    publish_synthetic_model(store)
    return store


class _RobotBoundary:
    """机械臂协议边界替身，记录外部可观察运动和吸盘状态。"""

    calibration_gear = "SLOW"

    def __init__(self, store: PlacementCorrectionStore):
        self.pose = RobotPose(x=0.30, y=-0.20, z=0.20)
        self.store = store
        self.commands: list[tuple] = []
        self.holding = False

    @property
    def is_connected(self):
        return True

    async def probe(self):
        return True

    def waypoint_readiness(self, names):
        return [{"waypoint": name, "ok": True} for name in names]

    async def goto_waypoint(self, name, speed_gear=None):
        self.commands.append(("goto", name))
        self.pose = RobotPose(x=0.30, y=-0.20 if name == SOURCE_AREA_OBS else 0.20, z=0.20)
        return True

    async def get_pose(self):
        return self.pose

    def compute_pick_target(self, target: PickTarget):
        return RobotPose(x=target.x, y=target.y, z=target.z)

    def compute_raw_place_target(self, target: PickTarget):
        return RobotPose(x=target.x, y=target.y, z=target.z)

    async def pick_at(self, target, speeds=None):
        self.commands.append(("pick", target.z))
        self.holding = True
        return True

    async def move_line_to(self, pose, speed_gear=None):
        self.commands.append(("movel", pose.z, pose.quaternion))
        self.pose = pose
        return True

    async def move_rel(self, dx, dy, dz, speed_gear="MEDIUM"):
        self.commands.append(("move_rel", dx, dy, dz))
        self.pose = replace(self.pose, x=self.pose.x + dx, y=self.pose.y + dy, z=self.pose.z + dz)
        return True

    async def rotate_rel(self, droll, dpitch, dyaw, speed_gear="MEDIUM"):
        self.commands.append(("rotate_rel", droll, dpitch, dyaw))
        return True

    async def release(self):
        assert self.store.load_samples(), "确认事务必须先完成样本落盘，才能释放"
        self.commands.append(("release",))
        self.holding = False
        return True


class _VisionBoundary:
    def __init__(self, image_path):
        self.image_path = str(image_path)

    @property
    def is_connected(self):
        return True

    async def probe(self):
        return True

    def _result(self, obj, pose):
        # 服务侧 _observation_evidence 仍读 layer/purpose 属性（#590 待清理），
        # 测试替身补齐这两项以满足鸭子类型，业务字段走新 VisionSelectionResult。
        result = VisionSelectionResult(obj, [], "first_available", image_path=self.image_path)
        result.layer = "default"
        result.purpose = "tray_floor"
        return result

    async def find_block_detailed(self, color, pose, *, waypoint):
        obj = BlockObject(x=0.31, y=-0.19, z=0.10, color=color, capture_pose=pose)
        return self._result(obj, pose)

    async def find_tray_detailed(self, color, pose, *, waypoint):
        obj = TrayObject(x=0.40, y=0.20, z=0.10, color=color, capture_pose=pose)
        return self._result(obj, pose)


def _service(tmp_path, robot_type=_RobotBoundary):
    image_path = tmp_path / "capture.jpeg"
    image_path.write_bytes(b"evidence")
    store = PlacementCorrectionStore(tmp_path)
    robot = robot_type(store)
    motion = MotionManager(
        MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
        robot,
    )
    service = PlacementCorrectionService(
        robot=robot,
        vision=_VisionBoundary(image_path),
        camera_model_store=_camera_model_store(tmp_path),
        store=store,
        config=AppConfig(_env_file=None, vision_backend="opencv", release_settle_s=0.0),
        motion=motion,
        is_task_busy=lambda: False,
    )
    return service, robot, store


@pytest.fixture()
def placement_client(tmp_path):
    service, robot, store = _service(tmp_path)
    app = FastAPI()
    app.include_router(create_placement_correction_router(service), prefix="/api")
    return TestClient(app), service, robot, store


def test_complete_session_returns_public_contract(placement_client):
    client, _service, _robot, _store = placement_client

    started = client.post(
        "/api/placement-correction/session/start",
        json=placement_start("RED", "BLUE", True),
    )
    assert started.status_code == 200
    assert started.json()["stage"] == "manual"

    jogged = client.post(
        "/api/placement-correction/session/jog",
        json=placement_jog("z", -1, translation_step_mm=2.0, rotation_step_deg=0.5),
    )
    assert jogged.status_code == 200
    assert jogged.json()["live_correction"]["translation_m"][2] == pytest.approx(0.0)

    confirmed = client.post("/api/placement-correction/session/step/manual/confirm")
    assert confirmed.status_code == 200
    body = confirmed.json()
    assert body["stage"] == "complete"
    assert body["sample"]["status"]["active"] is True


def test_abnormal_sample_activation_routes_return_public_contract(placement_client):
    client, _service, _robot, _store = placement_client
    client.post(
        "/api/placement-correction/session/start",
        json=placement_start("RED", "BLUE", True),
    )
    for step in (10.0, 2.0):
        moved = client.post(
            "/api/placement-correction/session/jog",
            json=placement_jog("x", 1, translation_step_mm=step, rotation_step_deg=0.5),
        )
        assert moved.status_code == 200
    assert moved.json()["abnormal_now"] is True
    confirmed = client.post("/api/placement-correction/session/step/manual/confirm")
    sample = confirmed.json()["sample"]
    assert sample["status"] == {"abnormal": True, "active": True, "forced": False}

    disabled = client.post(
        f"/api/placement-correction/samples/{sample['id']}/activation", json=sample_activation(False)
    )
    assert disabled.status_code == 200
    assert disabled.json()["sample"]["status"]["active"] is False
    enabled = client.post(f"/api/placement-correction/samples/{sample['id']}/activation", json=sample_activation(True))
    assert enabled.status_code == 200
    assert enabled.json()["sample"]["status"]["active"] is True


def test_complete_requires_explicit_continue_or_end(placement_client):
    client, _service, _robot, _store = placement_client
    start_payload = placement_start("RED", "BLUE", True)
    assert client.post("/api/placement-correction/session/start", json=start_payload).status_code == 200
    assert client.post("/api/placement-correction/session/step/manual/confirm").status_code == 200

    blocked = client.post("/api/placement-correction/session/start", json=start_payload)
    assert blocked.status_code == 409
    continued = client.post("/api/placement-correction/session/continue")
    assert continued.status_code == 200
    assert continued.json()["session"]["stage"] == "idle"
    assert client.post("/api/placement-correction/session/start", json=start_payload).status_code == 200


def test_approach_margin_is_validated_and_persisted(placement_client):
    client, _service, _robot, _store = placement_client
    invalid = client.put("/api/placement-correction/settings", json=placement_settings(0.6))
    assert invalid.status_code == 400
    saved = client.put("/api/placement-correction/settings", json=placement_settings(5.0))
    assert saved.status_code == 200
    assert saved.json()["settings"]["approach_margin_mm"] == 5.0


def test_sample_activation_is_rejected_during_held_manual_session(placement_client):
    client, _service, _robot, _store = placement_client
    payload = placement_start("RED", "BLUE", True)
    client.post("/api/placement-correction/session/start", json=payload)
    completed = client.post("/api/placement-correction/session/step/manual/confirm").json()
    sample_id = completed["sample"]["id"]
    client.post("/api/placement-correction/session/continue")
    client.post("/api/placement-correction/session/start", json=payload)

    response = client.post(
        f"/api/placement-correction/samples/{sample_id}/activation",
        json=sample_activation(False),
    )

    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"
