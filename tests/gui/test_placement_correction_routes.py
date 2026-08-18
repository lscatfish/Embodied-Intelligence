"""放置校正 REST 会话接缝：真实服务、真实目录，仅替换硬件边界。"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.homography_catalog import (
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_TRAY_FLOOR,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.calibration.placement import PlacementCorrectionStore
from embodied_agent.calibration.placement_session import PlacementCorrectionService
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.placement_correction import create_placement_correction_router
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.placement_math import PickTarget
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.opencv.homography import HomographyModel
from embodied_agent.vision.service import VisionSelectionResult
from robot_protocol.pose import RobotPose


def _catalog(root) -> HomographyCatalog:
    catalog = HomographyCatalog(root / "homography")
    model = HomographyModel.from_matrix(np.eye(3), reprojection_error=0.2, point_count=9)
    for waypoint, purpose, anchor_z, pose in (
        ("source_area_obs", None, 0.10, RobotPose(x=0.30, y=-0.20, z=0.20)),
        ("target_area_obs", PURPOSE_TRAY_FLOOR, 0.09, RobotPose(x=0.30, y=0.20, z=0.20)),
        ("target_area_obs", PURPOSE_TRAY_BLOCK_TOP, 0.10, RobotPose(x=0.30, y=0.20, z=0.20)),
    ):
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope(waypoint, purpose), "default"),
                model,
                anchor_z=anchor_z,
                calibration_pose=pose,
            )
        )
    return catalog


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
        self.pose = RobotPose(x=0.30, y=-0.20 if name == "source_area_obs" else 0.20, z=0.20)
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

    async def find_block_detailed(self, color, pose, *, waypoint):
        obj = BlockObject(x=0.31, y=-0.19, z=0.10, color=color, capture_pose=pose)
        return VisionSelectionResult(obj, [], "first_available", image_path=self.image_path, layer="default")

    async def find_tray_detailed(self, color, pose, *, waypoint):
        obj = TrayObject(x=0.40, y=0.20, z=0.10, color=color, capture_pose=pose)
        return VisionSelectionResult(
            obj,
            [],
            "first_available",
            image_path=self.image_path,
            layer="default",
            purpose=PURPOSE_TRAY_FLOOR,
        )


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
        catalog=_catalog(tmp_path),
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
        json={"block_color": "RED", "tray_color": "BLUE", "scene_confirmed": True},
    )
    assert started.status_code == 200
    assert started.json()["stage"] == "manual"

    jogged = client.post(
        "/api/placement-correction/session/jog",
        json={"axis": "z", "direction": -1, "translation_step_mm": 2.0, "rotation_step_deg": 0.5},
    )
    assert jogged.status_code == 200
    assert jogged.json()["live_correction"]["translation_m"][2] == pytest.approx(0.0)

    confirmed = client.post("/api/placement-correction/session/confirm")
    assert confirmed.status_code == 200
    body = confirmed.json()
    assert body["stage"] == "complete"
    assert body["sample"]["status"]["active"] is True


def test_abnormal_sample_activation_routes_return_public_contract(placement_client):
    client, _service, _robot, _store = placement_client
    client.post(
        "/api/placement-correction/session/start",
        json={"block_color": "RED", "tray_color": "BLUE", "scene_confirmed": True},
    )
    for step in (10.0, 2.0):
        moved = client.post(
            "/api/placement-correction/session/jog",
            json={"axis": "x", "direction": 1, "translation_step_mm": step, "rotation_step_deg": 0.5},
        )
        assert moved.status_code == 200
    assert moved.json()["abnormal_now"] is True
    confirmed = client.post("/api/placement-correction/session/confirm")
    sample = confirmed.json()["sample"]
    assert sample["status"] == {"abnormal": True, "active": True, "forced": False}

    disabled = client.post(f"/api/placement-correction/samples/{sample['id']}/activation", json={"active": False})
    assert disabled.status_code == 200
    assert disabled.json()["sample"]["status"]["active"] is False
    enabled = client.post(f"/api/placement-correction/samples/{sample['id']}/activation", json={"active": True})
    assert enabled.status_code == 200
    assert enabled.json()["sample"]["status"]["active"] is True


def test_complete_requires_explicit_continue_or_end(placement_client):
    client, _service, _robot, _store = placement_client
    start_payload = {"block_color": "RED", "tray_color": "BLUE", "scene_confirmed": True}
    assert client.post("/api/placement-correction/session/start", json=start_payload).status_code == 200
    assert client.post("/api/placement-correction/session/confirm").status_code == 200

    blocked = client.post("/api/placement-correction/session/start", json=start_payload)
    assert blocked.status_code == 409
    continued = client.post("/api/placement-correction/session/continue")
    assert continued.status_code == 200
    assert continued.json()["session"]["stage"] == "idle"
    assert client.post("/api/placement-correction/session/start", json=start_payload).status_code == 200


def test_approach_margin_is_validated_and_persisted(placement_client):
    client, _service, _robot, _store = placement_client
    invalid = client.put("/api/placement-correction/settings", json={"approach_margin_mm": 0.6})
    assert invalid.status_code == 400
    saved = client.put("/api/placement-correction/settings", json={"approach_margin_mm": 5.0})
    assert saved.status_code == 200
    assert saved.json()["settings"]["approach_margin_mm"] == 5.0


def test_sample_activation_is_rejected_during_held_manual_session(placement_client):
    client, _service, _robot, _store = placement_client
    payload = {"block_color": "RED", "tray_color": "BLUE", "scene_confirmed": True}
    client.post("/api/placement-correction/session/start", json=payload)
    completed = client.post("/api/placement-correction/session/confirm").json()
    sample_id = completed["sample"]["id"]
    client.post("/api/placement-correction/session/continue")
    client.post("/api/placement-correction/session/start", json=payload)

    response = client.post(
        f"/api/placement-correction/samples/{sample_id}/activation",
        json={"active": False},
    )

    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"
