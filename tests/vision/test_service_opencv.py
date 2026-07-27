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
