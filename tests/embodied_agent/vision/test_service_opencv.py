# SPDX-License-Identifier: Apache-2.0
"""ticket-06: 托盘区检测 + VisionService OpenCV 集成（适配器输出绝对坐标米）。

托盘/方块按平面语义分流（#590）：槽检测走槽底存档平面 PLANE_SLOT_FLOOR、
方块类检测逐检测估高（plane=None）；模型未就绪显式 CalibrationNotReadyError。
"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402


class FakeOpenCVBackend:
    """模拟 OpenCV 后端：返回预设绝对坐标（米）。"""

    def __init__(self, results: dict[str, list] | None = None):
        self._results = results or {}
        self.calls: list[tuple[str, str]] = []

    async def detect(self, color: str, waypoint: str, capture_pose, *, plane=None) -> list:
        self.calls.append((color, waypoint))
        return self._results.get(f"{color}:{waypoint}", [])


class TestVisionServiceOpenCVIntegration:
    """VisionService 注入 OpenCV 后端后的行为。"""

    def _make_service(self, backend):
        from embodied_agent.vision.service import VisionService

        # vm=None：opencv 模式检测走 backend，capture/probe 才用 vm（本测试不涉及）
        return VisionService(vm=None, backend=backend)

    @pytest.mark.asyncio
    async def test_find_block_opencv_returns_world_coords(self):
        from embodied_agent.vision.models import VisionObject
        from robot_protocol.pose import RobotPose

        # 后端返回绝对坐标（米）
        obj = VisionObject(x=0.35, y=0.12, z=0.0, angle=15.0)
        backend = FakeOpenCVBackend({f"{EN_RED}:{SOURCE_AREA_OBS}": [obj]})
        svc = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_block(EN_RED, pose, waypoint=SOURCE_AREA_OBS)

        assert result is not None
        assert result.x == pytest.approx(0.35)
        assert backend.calls == [(EN_RED, SOURCE_AREA_OBS)]

    @pytest.mark.asyncio
    async def test_find_tray_opencv(self):
        from embodied_agent.vision.models import VisionObject
        from robot_protocol.pose import RobotPose

        obj = VisionObject(x=0.2, y=0.3, z=0.0, angle=0.0)
        backend = FakeOpenCVBackend({f"{EN_YELLOW}:{TARGET_AREA_OBS}": [obj]})
        svc = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_tray(EN_YELLOW, pose, waypoint=TARGET_AREA_OBS)

        assert result is not None
        assert result.x == pytest.approx(0.2)
        assert backend.calls == [(EN_YELLOW, TARGET_AREA_OBS)]

    @pytest.mark.asyncio
    async def test_confirm_placed_opencv_disappeared(self):
        from robot_protocol.pose import RobotPose

        # 后端返回空 = 色块消失 = 放置成功
        backend = FakeOpenCVBackend({})
        svc = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.confirm_placed(EN_YELLOW, pose, waypoint=TARGET_AREA_OBS)
        assert result is True

    @pytest.mark.asyncio
    async def test_confirm_placed_opencv_still_visible(self):
        from embodied_agent.vision.models import VisionObject
        from robot_protocol.pose import RobotPose

        obj = VisionObject(x=0.2, y=0.3, z=0.0, angle=0.0)
        backend = FakeOpenCVBackend({f"{EN_YELLOW}:{TARGET_AREA_OBS}": [obj]})
        svc = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.confirm_placed(EN_YELLOW, pose, waypoint=TARGET_AREA_OBS)
        assert result is False

    @pytest.mark.asyncio
    async def test_disambiguation_excludes_placed(self):
        from embodied_agent.vision.models import VisionObject
        from robot_protocol.pose import RobotPose

        # 两个同色候选（绝对坐标米），一个在已放置位置附近
        obj_near = VisionObject(x=0.1, y=0.1, z=0.0, angle=0.0)  # 靠近已放置
        obj_far = VisionObject(x=0.4, y=0.4, z=0.0, angle=0.0)  # 远离
        backend = FakeOpenCVBackend({f"{EN_RED}:{SOURCE_AREA_OBS}": [obj_near, obj_far]})
        svc = self._make_service(backend)

        # 已放置位置 (0.1, 0.1) 由调用方经 exclude_near 传入（issue #311：视觉不持有任务状态）
        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_block_detailed(EN_RED, pose, waypoint=SOURCE_AREA_OBS, exclude_near=[(0.1, 0.1)])

        # 应排除 obj_near，返回 obj_far
        assert result.selected is not None
        assert result.selected.x == pytest.approx(0.4)


class FakePlaneBackend(OpenCVDetectBackend):
    """OpenCV 测试 adapter：记录 plane 参数 + 返回预设对象（#590 平面语义）。"""

    def __init__(self, objects: list):
        self._objects = objects
        self.calls: list[tuple[str, str, str | None]] = []  # (color, waypoint, plane)

    async def detect(self, color: str, waypoint: str, capture_pose, *, plane=None) -> list:
        self.calls.append((color, waypoint, plane))
        return self._objects

    async def detect_with_evidence(self, color: str, waypoint: str, capture_pose, *, plane=None):
        from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch

        self.calls.append((color, waypoint, plane))
        return OpenCVDetectionBatch(objects=list(self._objects), detections=[], image_path="", plane=plane)

    async def detect_colors(self, colors, waypoint, capture_pose, *, plane=None):
        """一图多色（issue #208 协议成员）：逐色返回同批预设对象（本测试不触发，仅满足协议）。"""
        from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch

        return {
            color: OpenCVDetectionBatch(objects=list(self._objects), detections=[], image_path="", plane=plane)
            for color in colors
        }


class TestTrayPlaneSemantics:
    """托盘/方块按平面语义分流（#590）；模型未就绪显式报错。"""

    def _make_service(self, backend):
        from embodied_agent.vision.service import VisionService

        return VisionService(vm=None, backend=backend)

    def _pose(self):
        from robot_protocol.pose import RobotPose

        return RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)

    @pytest.mark.asyncio
    async def test_find_tray_uses_slot_floor_plane(self):
        """业务路径：find_tray 以槽底存档平面 PLANE_SLOT_FLOOR 传给后端。"""
        from embodied_agent.vision.models import VisionObject
        from embodied_agent.vision.opencv.backend import PLANE_SLOT_FLOOR

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakePlaneBackend([obj])
        svc = self._make_service(backend)

        result = await svc.find_tray(EN_YELLOW, self._pose(), waypoint=TARGET_AREA_OBS)

        assert result is not None
        assert backend.calls[0][2] == PLANE_SLOT_FLOOR  # 槽底存档平面解算 XY
        assert result.x == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_find_block_uses_per_detection_estimate(self):
        """方块类检测 plane=None：逐检测估高（#590）。"""
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.35, y=0.12, z=0.06, angle=15.0)
        backend = FakePlaneBackend([obj])
        svc = self._make_service(backend)

        result = await svc.find_block(EN_RED, self._pose(), waypoint=SOURCE_AREA_OBS)

        assert result is not None
        assert backend.calls[0][2] is None  # 逐检测估高（无存档平面）

    @pytest.mark.asyncio
    async def test_detect_trays_raw_entry_uses_slot_floor(self):
        """裸入口 detect_trays 同样以槽底存档平面解算（GUI 证据展示与业务同源）。"""
        from embodied_agent.vision.models import VisionObject
        from embodied_agent.vision.opencv.backend import PLANE_SLOT_FLOOR

        backend = FakePlaneBackend([VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)])
        svc = self._make_service(backend)

        objects = await svc.detect_trays(EN_YELLOW, self._pose(), waypoint=TARGET_AREA_OBS)

        assert backend.calls[0][2] == PLANE_SLOT_FLOOR
        assert objects[0].x == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_missing_model_raises_uncalibrated(self, tmp_path):
        """模型未就绪（store 未发布）：托盘检测显式 CalibrationNotReadyError(uncalibrated)。"""
        from embodied_agent.camera.store import CameraModelStore
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        store = CameraModelStore(tmp_path / "camera_model.json")  # 未发布 → 未标定
        backend = OpenCVDetectBackend.load_all(
            store,
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        )
        svc = self._make_service(backend)

        with pytest.raises(CalibrationNotReadyError) as exc_info:
            await svc.detect_trays(EN_YELLOW, self._pose(), waypoint=TARGET_AREA_OBS)
        assert exc_info.value.reason == "uncalibrated"

    @pytest.mark.asyncio
    async def test_slot_floor_without_archives_raises_plane_not_calibrated(self, tmp_path):
        """模型已发布但平面存档缺省（issue #649：模块 1 完成、模块 2 未做）：
        槽检测（plane=slot_floor）明确 PlaneNotCalibratedError，不静默用错平面。"""
        import numpy as np
        from camera_model_testkit import flange_pose, synthetic_model

        from embodied_agent.camera.store import CameraModelStore
        from embodied_agent.vision.opencv.backend import PlaneNotCalibratedError
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        # 槽检测先 CAPTURE 再校验平面语义，图像目录须有一帧（缺档检查在拍照后触发）
        image_path = tmp_path / "00_frame.jpeg"
        cv2.imwrite(str(image_path), np.zeros((480, 640), dtype=np.uint8))
        store = CameraModelStore(tmp_path / "camera_model.json")
        store.publish(synthetic_model(), plane_archives=None)
        backend = OpenCVDetectBackend.load_all(
            store,
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        )
        svc = self._make_service(backend)

        # 拍照位姿朝向 = 标定基准朝向（否则先被朝向闸拦截，测不到存档缺省语义）
        with pytest.raises(PlaneNotCalibratedError, match="平面未标定"):
            await svc.detect_trays(EN_YELLOW, flange_pose(), waypoint=TARGET_AREA_OBS)
