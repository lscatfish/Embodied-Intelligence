"""ticket-06: 托盘区检测 + VisionService OpenCV 集成。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


class FakeOpenCVBackend:
    """模拟 OpenCV 后端：返回预设世界坐标。"""

    def __init__(self, results: dict[str, list] | None = None):
        self._results = results or {}
        self.calls: list[tuple[str, str]] = []

    async def detect(self, color: str, waypoint: str, **kwargs) -> list:
        from embodied_agent.vision.models import VisionObject

        self.calls.append((color, waypoint))
        return self._results.get(f"{color}:{waypoint}", [])


class TestVisionServiceOpenCVIntegration:
    """VisionService 注入 OpenCV 后端后的行为。"""

    def _make_service(self, backend):
        from embodied_agent.config import AppConfig
        from embodied_agent.transform.coordinate import CoordinateTransform
        from embodied_agent.vision.service import VisionService, WorldState

        cfg = AppConfig(_env_file=None)
        transform = CoordinateTransform(cfg)
        world = WorldState()
        # vm=None 因为 opencv 模式不需要 VM 检测
        svc = VisionService(vm=None, transform=transform, world=world, backend=backend)
        return svc, world

    @pytest.mark.asyncio
    async def test_find_block_opencv_returns_world_coords(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        # 后端返回世界坐标 (mm)
        obj = VisionObject(x=350.0, y=120.0, angle=15.0)
        backend = FakeOpenCVBackend({"RED:source_area_obs": [obj]})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_block("RED", pose, waypoint="source_area_obs")

        assert result is not None
        assert result.color == "RED"
        # 世界坐标（mm → m 由 service 内部处理）
        assert backend.calls == [("RED", "source_area_obs")]

    @pytest.mark.asyncio
    async def test_find_tray_opencv(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        obj = VisionObject(x=200.0, y=300.0, angle=0.0)
        backend = FakeOpenCVBackend({"YELLOW:target_area_obs": [obj]})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_tray("YELLOW", pose, waypoint="target_area_obs")

        assert result is not None
        assert result.color == "YELLOW"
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

        obj = VisionObject(x=200.0, y=300.0, angle=0.0)
        backend = FakeOpenCVBackend({"YELLOW:target_area_obs": [obj]})
        svc, _ = self._make_service(backend)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.confirm_placed("YELLOW", pose, waypoint="target_area_obs")
        assert result is False

    @pytest.mark.asyncio
    async def test_disambiguation_excludes_placed(self):
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.models import VisionObject

        # 两个同色候选，一个在已放置位置附近
        obj_near = VisionObject(x=100.0, y=100.0, angle=0.0)  # 靠近已放置
        obj_far = VisionObject(x=400.0, y=400.0, angle=0.0)  # 远离
        backend = FakeOpenCVBackend({"RED:source_area_obs": [obj_near, obj_far]})
        svc, world = self._make_service(backend)

        # 标记 (0.1, 0.1) 为已放置位置（对应 obj_near 的 100mm/1000=0.1m）
        world.placed_positions.append((0.1, 0.1))

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        result = await svc.find_block("RED", pose, waypoint="source_area_obs")

        # 应排除 obj_near，返回 obj_far
        assert result is not None
        assert result.x == 400.0
