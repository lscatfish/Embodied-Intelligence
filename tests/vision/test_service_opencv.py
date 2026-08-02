"""ticket-06: 托盘区检测 + VisionService OpenCV 集成（适配器输出绝对坐标米）。"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")


class FakeOpenCVBackend:
    """模拟 OpenCV 后端：返回预设绝对坐标（米）。"""

    def __init__(self, results: dict[str, list] | None = None):
        self._results = results or {}
        self.calls: list[tuple[str, str]] = []

    async def detect(self, color: str, waypoint: str, capture_pose, *, layer=None, purpose=None) -> list:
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
    """模拟 OpenCV 证据后端：记录层/用途参数 + 放置高度（issue #159）。

    结构上满足 EvidenceBackend 协议（color_profiles/runtime_readiness/
    detect_with_evidence/detect_colors/detect_pixels/find_candidates + purpose 两方法）。
    """

    def __init__(self, objects: list, place_z: float | None = 0.244):
        self._objects = objects
        self._place_z = place_z
        self.calls: list[tuple[str, str, str | None, str | None]] = []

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
        return None

    def place_anchor_z(self, waypoint: str) -> float | None:
        return self._place_z

    def reload(self, waypoint: str) -> None:
        pass

    def remove(self, waypoint: str) -> None:
        pass

    async def detect(self, color: str, waypoint: str, capture_pose, *, layer=None, purpose=None) -> list:
        self.calls.append((color, waypoint, layer, purpose))
        return self._objects

    async def detect_with_evidence(self, color: str, waypoint: str, capture_pose, *, layer=None, purpose=None):
        from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch

        self.calls.append((color, waypoint, layer, purpose))
        return OpenCVDetectionBatch(objects=list(self._objects), detections=[], image_path="", layer=layer, purpose=purpose)

    async def detect_colors(self, colors, waypoint, capture_pose, *, layer=None, purpose=None):
        """一图多色（issue #208 协议成员）：逐色返回同批预设对象（本测试不触发，仅满足协议）。"""
        from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch

        return {
            color: OpenCVDetectionBatch(objects=list(self._objects), detections=[], image_path="", layer=layer, purpose=purpose)
            for color in colors
        }


class TestTrayPurposeLayers:
    """托盘链路按用途文件夹切层 + 放置 z 覆写 + 缺层显式报错（issue #159）。"""

    def _make_service(self, backend):
        from embodied_agent.vision.service import VisionService, WorldState

        world = WorldState()
        return VisionService(vm=None, backend=backend, world=world), world

    def _pose(self):
        from embodied_agent.robot.pose import RobotPose

        return RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)

    @pytest.mark.asyncio
    async def test_find_tray_uses_tray_floor_scope_and_place_z(self):
        """业务路径：按 tray_floor 作用域解算 XY；z 覆写为槽内物块层 anchor_z。"""
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakeTrayPurposeBackend([obj], place_z=0.244)
        svc, _ = self._make_service(backend)

        result = await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs")

        assert result is not None
        assert backend.calls[0][2] is None  # 层缺省（作用域默认层由后端解析）
        assert backend.calls[0][3] == "tray_floor"  # 用途文件夹作用域传入后端
        assert result.z == pytest.approx(0.244)  # 放置工作高度覆写（不再用检测层 0.234）

    @pytest.mark.asyncio
    async def test_find_tray_explicit_layer_wins(self):
        """显式传层时用途作用域不生效（调试/校核指定层场景）。"""
        from embodied_agent.vision.models import VisionObject

        backend = FakeTrayPurposeBackend([VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)])
        svc, _ = self._make_service(backend)

        await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs", layer="manual")

        assert backend.calls[0][2] == "manual"
        assert backend.calls[0][3] is None

    @pytest.mark.asyncio
    async def test_find_tray_explicit_layer_keeps_detection_z(self):
        """显式传层的调试路径：z 维持检测层 anchor_z，不做放置高度覆写。"""
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakeTrayPurposeBackend([obj], place_z=0.244)
        svc, _ = self._make_service(backend)

        result = await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs", layer="manual")

        assert result is not None
        assert result.z == pytest.approx(0.234)

    @pytest.mark.asyncio
    async def test_find_tray_missing_block_top_raises(self):
        """槽内物块层缺失（place_anchor_z None）：显式报 CalibrationNotReadyError——零跨用途回退。

        沿用检测层（底板层）的槽底高度会让 press 点压到槽底以下（#125 撞机同类）。
        """
        from embodied_agent.vision.models import VisionObject
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        obj = VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)
        backend = FakeTrayPurposeBackend([obj], place_z=None)
        svc, _ = self._make_service(backend)

        with pytest.raises(CalibrationNotReadyError) as exc_info:
            await svc.find_tray("YELLOW", self._pose(), waypoint="target_area_obs")
        assert exc_info.value.purpose == "tray_block_top"

    @pytest.mark.asyncio
    async def test_detect_trays_raw_entry_also_switches(self):
        """裸入口 detect_trays 同样切作用域 + 覆写 z（GUI 证据展示与业务同源）。"""
        from embodied_agent.vision.models import VisionObject

        backend = FakeTrayPurposeBackend([VisionObject(x=0.2, y=0.3, z=0.234, angle=0.0)])
        svc, _ = self._make_service(backend)

        objects = await svc.detect_trays("YELLOW", self._pose(), waypoint="target_area_obs")

        assert backend.calls[0][3] == "tray_floor"
        assert objects[0].z == pytest.approx(0.244)
