"""固定偏移校核测试（calibration/offset.py + transform dz/dr 补偿）。"""

from __future__ import annotations

import math

import pytest

from embodied_agent.calibration.offset import (
    CalibrationService,
    CalibrationStore,
    normalize_angle_deg,
)
from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.models import BlockObject, TrayObject


def _pose(x=0.3, y=-0.2, z=0.15, rz_deg=0.0):
    qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, math.radians(rz_deg))
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


class TestNormalizeAngle:
    def test_within_range(self):
        assert normalize_angle_deg(30.0) == 30.0
        assert normalize_angle_deg(-45.0) == -45.0

    def test_wraps(self):
        assert normalize_angle_deg(190.0) == pytest.approx(-170.0)
        assert normalize_angle_deg(-190.0) == pytest.approx(170.0)
        assert normalize_angle_deg(360.0) == pytest.approx(0.0)


class TestCalibrationStore:
    def test_samples_roundtrip(self, tmp_path):
        store = CalibrationStore(str(tmp_path))
        assert store.load_samples() == []
        samples = [{"id": 1, "dx": 0.001, "dy": -0.002, "dz": 0.0, "dr": 1.5}]
        store.save_samples(samples)
        assert store.load_samples() == samples

    def test_offset_roundtrip(self, tmp_path):
        store = CalibrationStore(str(tmp_path))
        assert store.load_offset() is None  # 文件不存在 → None（回退 .env）
        store.save_offset({"dx": 0.001, "dy": 0.002, "dz": -0.001, "dr": 2.0})
        offset = store.load_offset()
        assert offset["dx"] == pytest.approx(0.001)
        assert offset["dr"] == pytest.approx(2.0)

    def test_offset_missing_fields_default_zero(self, tmp_path):
        store = CalibrationStore(str(tmp_path))
        store.save_offset({"dx": 0.005})
        offset = store.load_offset()
        assert offset["dy"] == 0.0 and offset["dz"] == 0.0 and offset["dr"] == 0.0


class TestTransformOffset:
    def test_default_zero_matches_config(self):
        t = CoordinateTransform(AppConfig(_env_file=None))
        assert t.offset == {"dx": 0.0, "dy": 0.0, "dz": 0.0, "dr": 0.0}

    def test_dz_raises_work_z(self):
        config = AppConfig(_env_file=None)
        config.work_z = 0.10
        t = CoordinateTransform(config)
        t.set_offset(0.0, 0.0, dz=0.005)
        _, _, z = t.camera_to_robot(0.0, 0.0, _pose())
        assert z == pytest.approx(0.105)

    def test_dr_rotates_pick_rz(self):
        t = CoordinateTransform(AppConfig(_env_file=None))
        t.set_offset(0.0, 0.0, dr=10.0)
        block = BlockObject(x=0.0, y=0.0, angle=30.0, capture_pose=_pose())
        target = t.compute_pick_target(block, block.capture_pose)
        assert math.degrees(target.rz) == pytest.approx(40.0)

    def test_dr_rotates_place_rz_keeping_rx_ry(self):
        t = CoordinateTransform(AppConfig(_env_file=None))
        t.set_offset(0.0, 0.0, dr=15.0)
        tray = TrayObject(x=0.0, y=0.0, angle=0.0, capture_pose=_pose(rz_deg=20.0))
        target = t.compute_place_target(tray, tray.capture_pose)
        assert math.degrees(target.rz) == pytest.approx(35.0)
        assert target.rx == pytest.approx(0.0)
        assert target.ry == pytest.approx(0.0)

    def test_dx_dy_shift_base(self):
        t = CoordinateTransform(AppConfig(_env_file=None))
        t.set_offset(0.01, -0.02)
        x, y, _ = t.camera_to_robot(100.0, 50.0, _pose(x=0.3, y=-0.2))
        assert x == pytest.approx(0.3 + 0.1 + 0.01)
        assert y == pytest.approx(-0.2 + 0.05 - 0.02)


# ─── 校核流程（mock 机器人/视觉） ───


class MockRobot:
    def __init__(self):
        self.pose = _pose()
        self.moves: list[str] = []

    async def goto_waypoint(self, name):
        self.moves.append(f"goto:{name}")
        return True

    async def move_to(self, pose):
        self.moves.append(f"move:{pose.x:.3f},{pose.y:.3f}")
        return True

    async def get_pose(self):
        return self.pose


class MockVision:
    def __init__(self):
        self.block = BlockObject(x=40.0, y=-15.0, angle=5.0, color="RED", capture_pose=_pose())
        self.tray = TrayObject(x=10.0, y=30.0, angle=0.0, color="YELLOW", capture_pose=_pose())

    async def find_block(self, color, pose):
        return self.block

    async def find_tray(self, color, pose):
        return self.tray


class EmptyVision(MockVision):
    async def find_block(self, color, pose):
        return None


def _make_service(tmp_path, vision=None):
    config = AppConfig(_env_file=None)
    transform = CoordinateTransform(config)
    robot = MockRobot()
    service = CalibrationService(robot, vision or MockVision(), transform,
                                 CalibrationStore(str(tmp_path)))
    return service, robot, transform


class TestCalibrationService:
    @pytest.mark.asyncio
    async def test_pick_check_flow(self, tmp_path):
        """上半校核：识别 → 移动到理论位 → 人工微调后保存样本 → 差值正确。"""
        service, robot, transform = _make_service(tmp_path)
        target = await service.start_pick_check("红")
        assert "goto:source_area_obs" in robot.moves
        assert service.has_pending

        # 理论位 = 拍照位 + VM偏移（无补偿时）
        assert target.x == pytest.approx(0.3 + 0.040)
        assert target.y == pytest.approx(-0.2 - 0.015)

        # 模拟人工微调：吸盘多走了 +2mm x、-1mm y、+1mm z、多转了 3°
        robot.pose = _pose(x=target.x + 0.002, y=target.y - 0.001, z=target.z + 0.001,
                           rz_deg=math.degrees(target.rz) + 3.0)
        sample = await service.save_sample()
        assert sample["kind"] == "pick"
        assert sample["dx"] == pytest.approx(0.002)
        assert sample["dy"] == pytest.approx(-0.001)
        assert sample["dz"] == pytest.approx(0.001)
        assert sample["dr"] == pytest.approx(3.0)
        assert not service.has_pending

    @pytest.mark.asyncio
    async def test_place_check_uses_target_zone(self, tmp_path):
        service, robot, _ = _make_service(tmp_path)
        await service.start_place_check("黄")
        assert "goto:target_area_obs" in robot.moves

    @pytest.mark.asyncio
    async def test_start_fails_when_not_found(self, tmp_path):
        service, _, _ = _make_service(tmp_path, vision=EmptyVision())
        with pytest.raises(LookupError):
            await service.start_pick_check("红")

    @pytest.mark.asyncio
    async def test_save_sample_without_pending_raises(self, tmp_path):
        service, _, _ = _make_service(tmp_path)
        with pytest.raises(RuntimeError, match="待校核"):
            await service.save_sample()

    def test_compute_offset_average_and_apply(self, tmp_path):
        service, _, transform = _make_service(tmp_path)
        store = service._store
        store.save_samples([
            {"id": 1, "timestamp": "t", "kind": "pick", "theoretical": {}, "actual": {},
             "dx": 0.002, "dy": 0.0, "dz": 0.001, "dr": 2.0},
            {"id": 2, "timestamp": "t", "kind": "place", "theoretical": {}, "actual": {},
             "dx": 0.004, "dy": 0.002, "dz": -0.001, "dr": 4.0},
        ])
        offset = service.compute_offset()
        assert offset["dx"] == pytest.approx(0.003)
        assert offset["dy"] == pytest.approx(0.001)
        assert offset["dz"] == pytest.approx(0.0)
        assert offset["dr"] == pytest.approx(3.0)

        applied = service.apply_offset()
        # 热更新 transform + 持久化 offset.json
        assert transform.offset["dx"] == pytest.approx(0.003)
        assert store.load_offset() == applied

    def test_compute_offset_without_samples_raises(self, tmp_path):
        service, _, _ = _make_service(tmp_path)
        with pytest.raises(RuntimeError, match="没有校核样本"):
            service.compute_offset()

    def test_delete_sample(self, tmp_path):
        service, _, _ = _make_service(tmp_path)
        service._store.save_samples([
            {"id": 1, "dx": 0.0, "dy": 0.0, "dz": 0.0, "dr": 0.0},
            {"id": 2, "dx": 0.0, "dy": 0.0, "dz": 0.0, "dr": 0.0},
        ])
        assert service.delete_sample(1) is True
        assert [s["id"] for s in service.list_samples()] == [2]
        assert service.delete_sample(99) is False

    def test_offset_json_priority_over_env(self, tmp_path):
        """offset.json 存在时优先于 .env 的手动补偿值（cli 启动装配逻辑）。"""
        store = CalibrationStore(str(tmp_path))
        store.save_offset({"dx": 0.007, "dy": 0.0, "dz": 0.0, "dr": 0.0})
        config = AppConfig(_env_file=None)
        config.compensation_dx = 0.001
        transform = CoordinateTransform(config)
        saved = store.load_offset()
        if saved is not None:
            transform.set_offset(**saved)
        assert transform.offset["dx"] == pytest.approx(0.007)
