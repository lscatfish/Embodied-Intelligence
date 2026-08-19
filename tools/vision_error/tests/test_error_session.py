"""视觉误差测量会话编排测试（issue #255，issue #257 迁 tools/vision_error/）：fake 机械臂 + 打桩检测后端。

复用 tests/embodied_agent/vision/test_detect_colors.py 的 backend 注入先例（HomographyCatalog
真目录 + 打桩 _detect_sync），机械臂用假对象。断言走位序列、门槛拒绝、
掉色记录与落盘文件结构。
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from error_session import (  # noqa: E402
    SIX_COLORS,
    VisionErrorSessionError,
    VisionErrorSessionService,
)

from embodied_agent.calibration.homography_catalog import (  # noqa: E402
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402

OBS_POSE = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)


class _FakeRobot:
    """假机械臂：只提供只读接口（waypoint_pose/get_pose），走位必须走运动边界。"""

    def __init__(self, obs_pose: RobotPose = OBS_POSE, known_waypoints=("source_area_obs",)):
        self._pose = obs_pose
        self._obs = obs_pose
        self._known = set(known_waypoints)

    def waypoint_pose(self, name: str):
        return self._obs if name in self._known else None

    async def get_pose(self) -> RobotPose:
        return self._pose


class _FakeMotion:
    """假运动边界（HomographyMotion 替身）：记录 move_sweep 目标序列并更新臂位姿。"""

    def __init__(self, robot: _FakeRobot):
        self._robot = robot
        self.moves: list[RobotPose] = []

    async def move_sweep(self, pose: RobotPose):
        self.moves.append(pose)
        self._robot._pose = pose
        return True


class _CaptureVm:
    """CAPTURE 打桩：每次写一张真实 jpeg（会话要读图像尺寸）。"""

    def __init__(self, image_dir):
        self.count = 0
        self._dir = image_dir

    async def capture_task_card(self):
        self.count += 1
        image = np.full((96, 128, 3), 127, np.uint8)
        path = self._dir / f"00_20260802120000{self.count:02d}00.jpeg"
        cv2.imwrite(str(path), image)
        return str(path)


class _StubBackend(OpenCVDetectBackend):
    """打桩像素检测：per_color 给出各色固定检出，未列颜色视为掉色。"""

    def __init__(self, image_dir, vm, per_color: dict[str, list[dict]]):
        model = HomographyModel()
        model._matrix = np.array([[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]], dtype=np.float64)  # pixel * 0.5 = mm
        catalog = HomographyCatalog(image_dir / "homography")
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope("source_area_obs"), "default"),
                model,
                anchor_z=0.0,
                calibration_pose=OBS_POSE,
            )
        )
        super().__init__(calibrations=catalog.inventory(), image_dir=str(image_dir), vm_client=vm, catalog=catalog)
        self._per_color = per_color

    def _detect_sync(self, path, color, waypoint=None):
        from embodied_agent.vision.colors import to_en

        return [dict(det) for det in self._per_color.get(to_en(color), [])]


class _FirstOnlyBackend(_StubBackend):
    """某色仅首次调用检出（之后掉色）：掉色预期像素反投影测试用。"""

    def __init__(self, image_dir, vm, color, det):
        super().__init__(image_dir, vm, {})
        self._once = {color: det}

    def _detect_sync(self, path, color, waypoint=None):
        from embodied_agent.vision.colors import to_en

        key = to_en(color)
        if key in self._once:
            return [dict(self._once.pop(key))]
        return []


def _det(u: float, v: float) -> dict:
    return {
        "center_u": u,
        "center_v": v,
        "angle_deg": 0.0,
        "area": 400.0,
        "corners_px": [(u - 10, v - 10), (u + 10, v - 10), (u + 10, v + 10), (u - 10, v + 10)],
    }


def _make_session(tmp_path, robot=None, per_color=None, waypoint="source_area_obs"):
    """组合根：image_dir + vm + stub backend + fake 运动边界 + session（固定输出目录）。"""
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    vm = _CaptureVm(image_dir)
    if per_color is None:
        # 五色正常检出，PURPLE 全程掉色
        per_color = {color: [_det(200.0, 100.0)] for color in SIX_COLORS if color != "PURPLE"}
    backend = _StubBackend(image_dir, vm, per_color)
    robot = robot or _FakeRobot()
    motion = _FakeMotion(robot)
    session = VisionErrorSessionService(
        robot=robot,
        backend=backend,
        motion=motion,
        waypoint=waypoint,
        step_mm=25.0,
        output_dir=tmp_path / "vision_error" / "session",
    )
    return session, robot, vm, motion


class TestGridWalk:
    @pytest.mark.asyncio
    async def test_grid_sequence_and_capture(self, tmp_path):
        """grid3x3 步长 25mm：9 次走位（观察位+偏移），每站一次 CAPTURE。"""
        session, robot, vm, motion = _make_session(tmp_path)
        await session.start()
        outcomes = await session.run_grid()

        assert len(outcomes) == 9
        assert len(motion.moves) == 9
        assert vm.count == 9  # 每站只拍一张（六色同帧）
        expected_offsets = [(-0.025, -0.025), (0.0, -0.025), (0.025, -0.025), (-0.025, 0.0)]
        for move, (dx, dy) in zip(motion.moves[:4], expected_offsets):
            assert move.x == pytest.approx(OBS_POSE.x + dx)
            assert move.y == pytest.approx(OBS_POSE.y + dy)
            assert move.z == pytest.approx(OBS_POSE.z)
        assert all(o.status == "captured" for o in outcomes)

    @pytest.mark.asyncio
    async def test_world_coords_include_displacement_compensation(self, tmp_path):
        """样本世界坐标 = homography 解算 + 位移补偿（与生产同口径）。"""
        session, robot, _, _m = _make_session(tmp_path)
        await session.start()
        await session.run_grid()
        # 站位 0 偏移 (-25mm, -25mm)：RED 像素 (200,100) → 0.5*u - 25 = 75mm
        station0 = [s for s in session.samples if s.color == "RED" and s.station_index == 0][0]
        assert station0.world_x_mm == pytest.approx(75.0)
        assert station0.world_y_mm == pytest.approx(25.0)
        # 站位 4 = 中心（偏移 0）：世界坐标 = 纯像素映射
        station4 = [s for s in session.samples if s.color == "RED" and s.station_index == 4][0]
        assert station4.world_x_mm == pytest.approx(100.0)


class TestColorDropout:
    @pytest.mark.asyncio
    async def test_missing_color_recorded_not_error(self, tmp_path):
        """掉色：PURPLE 全程未检出 → 9 条缺失事件，不报错不中断。"""
        session, _, _, _m = _make_session(tmp_path)
        await session.start()
        outcomes = await session.run_grid()

        assert all(o.status == "captured" for o in outcomes)
        assert len(session.missing) == 9
        assert {m.color for m in session.missing} == {"PURPLE"}
        assert len(session.samples) == 5 * 9  # 其余五色每站各一样本
        assert {s.color for s in session.samples} == set(SIX_COLORS) - {"PURPLE"}


class TestPoseGate:
    @pytest.mark.asyncio
    async def test_z_deviation_rejects_station(self, tmp_path):
        """拍照位姿 Z 差 >±1mm：拒绝该样本并提示，不拍照不记录样本。"""
        robot = _FakeRobot()

        async def bad_pose():
            return replace(robot._pose, z=robot._pose.z + 0.002)  # +2mm

        robot.get_pose = bad_pose
        session, _, vm, _m = _make_session(tmp_path, robot=robot)
        await session.start()
        outcomes = await session.run_grid()

        assert vm.count == 0  # 门槛在 CAPTURE 前拦截
        assert all(o.status == "rejected" for o in outcomes)
        assert "Z" in outcomes[0].reject_reason
        assert len(session.samples) == 0

    @pytest.mark.asyncio
    async def test_rotation_deviation_rejects_station(self, tmp_path):
        """拍照位姿旋转差 >±0.2°：拒绝。"""
        from robot_protocol.pose import rpy_to_quaternion

        robot = _FakeRobot()
        qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, 0.005)  # yaw +0.29°

        async def bad_pose():
            return replace(robot._pose, qw=qw, qx=qx, qy=qy, qz=qz)

        robot.get_pose = bad_pose
        session, _, vm, _m = _make_session(tmp_path, robot=robot)
        await session.start()
        outcomes = await session.run_grid()

        assert vm.count == 0
        assert all(o.status == "rejected" for o in outcomes)
        assert "旋转" in outcomes[0].reject_reason


class TestManualCapture:
    @pytest.mark.asyncio
    async def test_manual_capture_after_grid(self, tmp_path):
        """手调补点：用户 jog 后回车拍照，站位 kind=manual。"""
        session, robot, vm, motion = _make_session(tmp_path)
        await session.start()
        await session.run_grid()
        robot._pose = replace(OBS_POSE, x=OBS_POSE.x + 0.04)  # 模拟用户 jog

        outcome = await session.capture_manual()

        assert outcome.status == "captured"
        assert outcome.station_index == 9
        assert vm.count == 10
        station = [s for s in session.stations if s.kind == "manual"][0]
        assert station.pose.x == pytest.approx(OBS_POSE.x + 0.04)


class TestPersistence:
    @pytest.mark.asyncio
    async def test_disk_layout(self, tmp_path):
        """落盘结构：每帧原图、每站位位姿、samples.json、report.txt。"""
        session, _, _, _m = _make_session(tmp_path)
        await session.start()
        await session.run_grid()
        report_path = await session.finalize()

        out = tmp_path / "vision_error" / "session"
        assert report_path == out / "report.txt"
        assert report_path.exists()
        assert "视觉误差" in report_path.read_text(encoding="utf-8")
        images = sorted(out.glob("station_*.jpeg"))
        assert len(images) == 9

        data = json.loads((out / "samples.json").read_text(encoding="utf-8"))
        assert data["waypoint"] == "source_area_obs"
        assert data["image_width"] == 128 and data["image_height"] == 96
        assert len(data["stations"]) == 9
        assert all("pose" in station and "x" in station["pose"] for station in data["stations"])
        assert len(data["samples"]) == 45
        assert len(data["missing"]) == 9
        sample = data["samples"][0]
        assert {"color", "station_index", "pixel_u", "pixel_v", "world_x_mm", "world_y_mm", "image", "pose"} <= set(
            sample
        )

    @pytest.mark.asyncio
    async def test_rejected_station_recorded_in_json(self, tmp_path):
        """被拒绝的站位也落盘（状态 + 原因），便于追溯。"""
        robot = _FakeRobot()

        async def bad_pose():
            return replace(robot._pose, z=robot._pose.z + 0.002)

        robot.get_pose = bad_pose
        session, _, _, _m = _make_session(tmp_path, robot=robot)
        await session.start()
        await session.run_grid()
        await session.finalize()

        data = json.loads((tmp_path / "vision_error" / "session" / "samples.json").read_text(encoding="utf-8"))
        assert all(station["status"] == "rejected" for station in data["stations"])
        assert data["stations"][0]["reject_reason"]


class TestMissingExpectedPixel:
    @pytest.mark.asyncio
    async def test_missing_event_expected_pixel_backprojected(self, tmp_path):
        """掉色事件含预期像素（spec：含站位与像素预期区域）：该色世界均值 → 减站位位移 → 单应逆映射。

        stub 单应：像素*0.5=mm。RED 仅站位 0（偏移 -25,-25mm）检出，像素(200,100)
        → 世界(75,25)；站位 1（偏移 0,-25mm）掉色 → 预期平面(75,50) → 像素(150,100)。
        从未检出的颜色预期像素为 None。
        """
        image_dir = tmp_path / "images"
        image_dir.mkdir()
        vm = _CaptureVm(image_dir)
        backend = _FirstOnlyBackend(image_dir, vm, "RED", _det(200.0, 100.0))
        robot = _FakeRobot()
        motion = _FakeMotion(robot)
        session = VisionErrorSessionService(
            robot=robot,
            backend=backend,
            motion=motion,
            waypoint="source_area_obs",
            step_mm=25.0,
            output_dir=tmp_path / "vision_error" / "session",
        )
        await session.start()
        await session.run_grid()

        red_missing = [m for m in session.missing if m.color == "RED"]
        assert len(red_missing) == 8  # 9 站位仅首站检出
        first = red_missing[0]  # 站位 1（偏移 0,-25mm）
        assert first.expected_u == pytest.approx(150.0)
        assert first.expected_v == pytest.approx(100.0)
        never_seen = [m for m in session.missing if m.color == "PURPLE"]
        assert never_seen
        assert all(m.expected_u is None and m.expected_v is None for m in never_seen)

        payload = json.loads((session.output_dir / "samples.json").read_text(encoding="utf-8"))
        red_entry = next(m for m in payload["missing"] if m["color"] == "RED")
        assert red_entry["expected_u"] == pytest.approx(150.0)
        assert red_entry["expected_v"] == pytest.approx(100.0)


class TestStartValidation:
    @pytest.mark.asyncio
    async def test_unknown_waypoint_raises(self, tmp_path):
        """点位未示教 → 显式报错（零兜底）。"""
        session, _, _, _m = _make_session(tmp_path, waypoint="nonexistent_wp")
        with pytest.raises(VisionErrorSessionError, match="点位"):
            await session.start()

    @pytest.mark.asyncio
    async def test_uncalibrated_waypoint_raises(self, tmp_path):
        """标定层缺失 → 显式报错（CalibrationNotReadyError 上浮）。"""
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        robot = _FakeRobot(known_waypoints=("target_area_obs",))
        session, _, _, _m = _make_session(tmp_path, robot=robot, waypoint="target_area_obs")
        with pytest.raises(CalibrationNotReadyError):
            await session.start()  # 有点位位姿但无标定层
