"""ticket-06: 托盘区检测 + VisionService OpenCV 集成（适配器输出绝对坐标米）。"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")


class FakeOpenCVBackend:
    """模拟 OpenCV 后端：返回预设绝对坐标（米）。"""

    def __init__(self, results: dict[str, list] | None = None):
        self._results = results or {}
        self.calls: list[tuple[str, str]] = []

    async def detect(self, color: str, waypoint: str, capture_pose, *, layer=None) -> list:
        self.calls.append((color, waypoint))
        return self._results.get(f"{color}:{waypoint}", [])


class TestVisionServiceOpenCVIntegration:
    """VisionService 注入 OpenCV 后端后的行为。"""

    def _make_service(self, backend):
        from embodied_agent.vision.service import VisionService, WorldState

        world = WorldState()
        # vm=None：opencv 模式检测走 backend，capture/probe 才用 vm（本测试不涉及）
        svc = VisionService(vm=None, backend=backend, world=world)
        return svc, world

    @pytest.mark.asyncio
    async def test_find_block_opencv_returns_world_coords(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        # 后端返回绝对坐标（米）
        obj = VisionObject(x=0.35, y=0.12, z=0.0, angle=15.0)
        backend = FakeOpenCVBackend({"RED:source_area_obs": [obj]})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_block("RED", pose, waypoint="source_area_obs")

        assert result is not None
        assert result.x == pytest.approx(0.35)
        assert backend.calls == [("RED", "source_area_obs")]

    @pytest.mark.asyncio
    async def test_find_tray_opencv(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.0, angle=0.0)
        backend = FakeOpenCVBackend({"YELLOW:target_area_obs": [obj]})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_tray("YELLOW", pose, waypoint="target_area_obs")

        assert result is not None
        assert result.x == pytest.approx(0.2)
        assert backend.calls == [("YELLOW", "target_area_obs")]

    @pytest.mark.asyncio
    async def test_confirm_placed_opencv_disappeared(self):
        from embodied_agent.robot.pose import RobotPose

        # 后端返回空 = 色块消失 = 放置成功
        backend = FakeOpenCVBackend({})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.confirm_placed("YELLOW", pose, waypoint="target_area_obs")
        assert result is True

    @pytest.mark.asyncio
    async def test_confirm_placed_opencv_still_visible(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.0, angle=0.0)
        backend = FakeOpenCVBackend({"YELLOW:target_area_obs": [obj]})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.confirm_placed("YELLOW", pose, waypoint="target_area_obs")
        assert result is False

    @pytest.mark.asyncio
    async def test_disambiguation_excludes_placed(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        # 两个同色候选（绝对坐标米），一个在已放置位置附近
        obj_near = VisionObject(x=0.1, y=0.1, z=0.0, angle=0.0)  # 靠近已放置
        obj_far = VisionObject(x=0.4, y=0.4, z=0.0, angle=0.0)  # 远离
        backend = FakeOpenCVBackend({"RED:source_area_obs": [obj_near, obj_far]})
        svc, world = self._make_service(backend)

        # 标记 (0.1, 0.1) 为已放置位置
        world.placed_positions.append((0.1, 0.1))

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_block("RED", pose, waypoint="source_area_obs")

        # 应排除 obj_near，返回 obj_far
        assert result is not None
        assert result.x == pytest.approx(0.4)


class FakeTrayPurposeBackend:
    """模拟 OpenCV 证据后端：记录层参数 + 用途层解析 + 放置高度（issue #132）。

    结构上满足 EvidenceBackend 协议（color_profiles/runtime_readiness/
    detect_with_evidence/detect_pixels/find_candidates + purpose 两方法）。
    """

    def __init__(self, objects: list, purpose: str | None = "02", place_z: float | None = 0.244):
        self._objects = objects
        self._purpose = purpose
        self._place_z = place_z
        self.calls: list[tuple[str, str, str | None]] = []

    @property
    def color_profiles(self):
        return None

    def runtime_readiness(self, required_colors):
        return []

    def detect_pixels(self, image, color, waypoint=None):
        return ([], "default")

    def find_candidates(self, image, waypoint=None):
        return []

    def purpose_layer(self, waypoint: str, purpose: str) -> str | None:
        return self._purpose

    def place_anchor_z(self, waypoint: str) -> float | None:
        return self._place_z

    def reload(self, waypoint: str) -> None:
        pass

    def remove(self, waypoint: str) -> None:
        pass

    async def detect(self, color: str, waypoint: str, capture_pose, *, layer=None) -> list:
        self.calls.append((color, waypoint, layer))
        return self._objects

    async def detect_with_evidence(self, color: str, waypoint: str, capture_pose, *, layer=None):
        from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch

        self.calls.append((color, waypoint, layer))
        return OpenCVDetectionBatch(objects=list(self._objects), detections=[], image_path="", layer=layer)


class TestTrayPurposeLayers:
    """托盘链路按用途切层 + 放置 z 覆写（issue #132）。"""

    def _make_service(self, backend):
        from embodied_agent.vision.service import VisionService, WorldState

        world = WorldState()
        return VisionService(vm=None, backend=backend, world=world), world

    def _pose(self):
        from embodied_agent.robot.pose import RobotPose

        return RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)

    @pytest.mark.asyncio
    async def test_find_tray_uses_purpose_layer_and_place_z(self):
        """layer 缺省：按指派切到底板层解算 XY；z 覆写为槽内物块顶层 anchor_z。"""
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakeTrayPurposeBackend([obj], purpose="02", place_z=0.244)
        svc, _ = self._make_service(backend)

        result = await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs")

        assert result is not None
        assert backend.calls[0][2] == "02"  # 底板层传入后端
        assert result.z == pytest.approx(0.244)  # 放置工作高度覆写（不再用检测层 0.234）

    @pytest.mark.asyncio
    async def test_find_tray_explicit_layer_wins(self):
        """显式传层时用途指派不生效（调试/校核指定层场景）。"""
        from embodied_agent.vision.models import VisionObject

        backend = FakeTrayPurposeBackend([VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)])
        svc, _ = self._make_service(backend)

        await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs", layer="manual")

        assert backend.calls[0][2] == "manual"

    @pytest.mark.asyncio
    async def test_find_tray_explicit_layer_keeps_detection_z(self):
        """显式传层的调试路径：z 维持检测层 anchor_z，不做放置高度覆写。"""
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakeTrayPurposeBackend([obj], purpose="02", place_z=0.244)
        svc, _ = self._make_service(backend)

        result = await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs", layer="manual")

        assert result is not None
        assert result.z == pytest.approx(0.234)

    @pytest.mark.asyncio
    async def test_find_tray_unassigned_keeps_current_behavior(self):
        """未指派用途：层走默认（None）、z 维持检测层 anchor_z——与 issue #132 前完全一致。"""
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakeTrayPurposeBackend([obj], purpose=None, place_z=None)
        svc, _ = self._make_service(backend)

        result = await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs")

        assert result is not None
        assert backend.calls[0][2] is None
        assert result.z == pytest.approx(0.234)

    @pytest.mark.asyncio
    async def test_detect_trays_raw_entry_also_switches(self):
        """裸入口 detect_trays 同样切层 + 覆写 z（GUI 证据展示与业务同源）。"""
        from embodied_agent.vision.models import VisionObject

        backend = FakeTrayPurposeBackend([VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)])
        svc, _ = self._make_service(backend)

        objects = await svc.detect_trays("YELLOW", self._pose(), waypoint="target_area_obs")

        assert backend.calls[0][2] == "02"
        assert objects[0].z == pytest.approx(0.244)
