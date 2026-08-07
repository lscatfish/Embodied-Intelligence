"""放置校正 REST 会话接缝：真实服务、真实目录，仅替换硬件边界。"""

from __future__ import annotations

import asyncio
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
from embodied_agent.calibration.placement_session import PlacementCorrectionError, PlacementCorrectionService
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.placement_correction import create_placement_correction_router
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.pose import PickTarget, RobotPose
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.opencv.homography import HomographyModel
from embodied_agent.vision.service import VisionSelectionResult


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


def test_complete_session_saves_active_sample_before_release(placement_client):
    client, _service, robot, store = placement_client

    started = client.post(
        "/api/placement-correction/session/start",
        json={"block_color": "RED", "tray_color": "BLUE", "scene_confirmed": True},
    )
    assert started.status_code == 200
    assert started.json()["stage"] == "manual"
    assert robot.commands[:2] == [("goto", "source_area_obs"), ("pick", 0.1)]
    assert robot.commands[-2][0] == "movel"  # 先在空中完成姿态，再下降到起始位
    assert robot.commands[-1][0] == "movel"
    assert robot.commands[-1][1] == pytest.approx(0.102)  # anchor_z + 默认 2mm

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
    assert len(store.load_samples()) == 1
    assert robot.commands[-2][0] == "release"
    assert robot.commands[-1][0] == "movel"


def test_abnormal_sample_is_saved_active_and_toggleable_without_force(placement_client):
    client, _service, _robot, store = placement_client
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
    # 超限样本也参与预计平均，保存前看到的即保存后得到的
    assert moved.json()["predicted_correction"]["translation_m"] == pytest.approx([0.012, 0.0, 0.002])
    confirmed = client.post("/api/placement-correction/session/confirm")
    sample = confirmed.json()["sample"]
    assert sample["status"] == {"abnormal": True, "active": True, "forced": False}
    assert store.load_samples()[0].active is True
    # 超限样本确认后立即进入全局平均（异常线只警告不拦截）
    status = client.get("/api/placement-correction").json()
    assert status["current_correction"]["translation_m"] == pytest.approx([0.012, 0.0, 0.002])

    disabled = client.post(f"/api/placement-correction/samples/{sample['id']}/activation", json={"active": False})
    assert disabled.status_code == 200
    assert disabled.json()["sample"]["status"]["active"] is False
    enabled = client.post(f"/api/placement-correction/samples/{sample['id']}/activation", json={"active": True})
    assert enabled.status_code == 200
    assert enabled.json()["sample"]["status"]["active"] is True
    assert store.load_samples()[0].active is True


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


def test_motion_hard_boundary_rejects_command_before_robot_moves(placement_client):
    client, _service, robot, _store = placement_client
    client.post(
        "/api/placement-correction/session/start",
        json={"block_color": "RED", "tray_color": "BLUE", "scene_confirmed": True},
    )
    before = list(robot.commands)
    for _ in range(3):
        assert (
            client.post(
                "/api/placement-correction/session/jog",
                json={"axis": "x", "direction": 1, "translation_step_mm": 10.0, "rotation_step_deg": 0.5},
            ).status_code
            == 200
        )
    rejected = client.post(
        "/api/placement-correction/session/jog",
        json={"axis": "x", "direction": 1, "translation_step_mm": 0.1, "rotation_step_deg": 0.5},
    )
    assert rejected.status_code == 409
    assert len([command for command in robot.commands if command[0] == "move_rel"]) == 3
    assert len(robot.commands) == len(before) + 3


def test_approach_margin_is_validated_and_persisted(placement_client):
    client, _service, _robot, store = placement_client
    invalid = client.put("/api/placement-correction/settings", json={"approach_margin_mm": 0.6})
    assert invalid.status_code == 400
    saved = client.put("/api/placement-correction/settings", json={"approach_margin_mm": 5.0})
    assert saved.status_code == 200
    assert store.load_settings()["approach_margin_mm"] == 5.0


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


@pytest.mark.asyncio
async def test_cancel_during_automatic_stops_after_current_atomic_command_and_keeps_suction(tmp_path):
    class BlockingRobot(_RobotBoundary):
        def __init__(self, store):
            super().__init__(store)
            self.target_motion_started = asyncio.Event()
            self.target_motion_release = asyncio.Event()

        async def goto_waypoint(self, name, speed_gear=None):
            await super().goto_waypoint(name, speed_gear)
            if name == "target_area_obs":
                self.target_motion_started.set()
                await self.target_motion_release.wait()
            return True

    service, robot, _store = _service(tmp_path, BlockingRobot)
    started = asyncio.create_task(service.start(block_color="RED", tray_color="BLUE", scene_confirmed=True))
    await robot.target_motion_started.wait()
    cancelling = asyncio.create_task(service.cancel())
    await asyncio.sleep(0)
    robot.target_motion_release.set()

    with pytest.raises(PlacementCorrectionError, match="安全取消"):
        await started
    cancelled = await cancelling
    assert cancelled["stage"] == "recovery_required"
    assert robot.holding is True
    assert not any(command[0] == "movel" for command in robot.commands)


@pytest.mark.asyncio
async def test_global_frontend_disconnect_timeout_safely_cancels_manual_session(tmp_path):
    service, robot, _store = _service(tmp_path)
    service.client_connected("browser")
    await service.start(block_color="RED", tray_color="BLUE", scene_confirmed=True)

    service.client_disconnected("browser", grace_seconds=0.01)
    await asyncio.sleep(0.03)

    assert service.session_view()["stage"] == "recovery_required"
    assert robot.holding is True


@pytest.mark.asyncio
async def test_sample_write_failure_keeps_object_held_at_current_pose(tmp_path):
    class FailingStore(PlacementCorrectionStore):
        def save_sample(self, sample):
            raise OSError("模拟原子写入失败")

    image_path = tmp_path / "capture.jpeg"
    image_path.write_bytes(b"evidence")
    store = FailingStore(tmp_path)
    robot = _RobotBoundary(store)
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
    await service.start(block_color="RED", tray_color="BLUE", scene_confirmed=True)
    pose_before = robot.pose

    with pytest.raises(OSError, match="原子写入失败"):
        await service.confirm()

    assert robot.holding is True
    assert robot.pose == pose_before
    assert not any(command[0] == "release" for command in robot.commands)
    assert store.load_samples() == []
    assert not list(store.evidence_dir.glob("*"))


@pytest.mark.asyncio
async def test_placement_session_keeps_snapshot_until_confirm(tmp_path):
    class SpeedRecordingRobot(_RobotBoundary):
        def __init__(self, store):
            super().__init__(store)
            self.profiles: list[tuple[str, str]] = []

        async def move_rel(self, dx, dy, dz, speed_gear="MEDIUM"):
            self.profiles.append(("move_rel", speed_gear))
            return await super().move_rel(dx, dy, dz, speed_gear)

    image_path = tmp_path / "capture.jpeg"
    image_path.write_bytes(b"evidence")
    store = PlacementCorrectionStore(tmp_path)
    robot = SpeedRecordingRobot(store)
    repository = MotionConfigurationRepository.create(tmp_path / "motion_assignments.json")
    service = PlacementCorrectionService(
        robot=robot,
        vision=_VisionBoundary(image_path),
        catalog=_catalog(tmp_path),
        store=store,
        config=AppConfig(_env_file=None, vision_backend="opencv", release_settle_s=0.0),
        motion=MotionManager(repository, robot),
        is_task_busy=lambda: False,
    )

    await service.start(block_color="RED", tray_color="BLUE", scene_confirmed=True)
    current = repository.load()
    assignments = dict(current.assignments)
    assignments[MotionActionId.PLACEMENT_TRANSLATION_JOG.value] = "SLOW"
    repository.save(assignments, expected_revision=current.revision)

    await service.jog(axis="x", direction=1, translation_step_mm=0.1, rotation_step_deg=0.5)
    assert robot.profiles[-1] == ("move_rel", "VERY_SLOW")

    await service.confirm()
    await service.continue_session()
    await service.start(block_color="RED", tray_color="BLUE", scene_confirmed=True)
    await service.jog(axis="x", direction=1, translation_step_mm=0.1, rotation_step_deg=0.5)
    assert robot.profiles[-1] == ("move_rel", "SLOW")
