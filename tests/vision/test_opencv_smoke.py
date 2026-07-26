"""ticket-07: OpenCV 视觉后端冒烟测试（端到端，无需真实设备）。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


def make_calibration_image(center: tuple[int, int], size_px: int = 60) -> np.ndarray:
    """生成标定用红色块图像。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    rect = ((center[0], center[1]), (size_px, size_px), 0)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    return img


class TestOpenCVSmokeEndToEnd:
    """完整冒烟：标定 → 检测 → 世界坐标 → VisionService 消歧。"""

    @pytest.fixture
    def calibrated_backend(self, tmp_path):
        """完成标定的 OpenCV 后端。"""
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        from embodied_agent.vision.opencv.detector import ColorDetector
        from embodied_agent.vision.opencv.homography import HomographyModel

        # 模拟 9 点标定（3x3 网格）
        model = HomographyModel(waypoint="source_area_obs")
        pairs = []
        for row in range(3):
            for col in range(3):
                u = 150.0 + col * 170
                v = 120.0 + row * 130
                x_mm = u * 0.5  # 简单缩放
                y_mm = v * 0.5
                pairs.append(((u, v), (x_mm, y_mm)))
        reproj = model.calibrate(pairs)
        assert reproj < 1.0
        model.save(base_dir=tmp_path)

        # 验证 load 往返
        loaded = HomographyModel(waypoint="source_area_obs")
        assert loaded.load(base_dir=tmp_path)
        assert loaded.is_calibrated

        backend = OpenCVDetectBackend(
            models={"source_area_obs": loaded},
            image_dir=str(tmp_path),
            detector=ColorDetector(),
        )
        return backend

    @pytest.mark.asyncio
    async def test_smoke_detect_after_calibration(self, calibrated_backend, tmp_path):
        """标定后检测：合成图像 → 世界坐标输出。"""
        img = make_calibration_image(center=(320, 240))
        img_path = tmp_path / "smoke.jpeg"
        cv2.imwrite(str(img_path), img)

        results = await calibrated_backend.detect("RED", "source_area_obs", image_path=str(img_path))
        assert len(results) == 1
        obj = results[0]
        # 320*0.5=160mm, 240*0.5=120mm（允许标定拟合误差）
        assert abs(obj.x - 160.0) < 5.0
        assert abs(obj.y - 120.0) < 5.0

    @pytest.mark.asyncio
    async def test_smoke_vision_service_integration(self, calibrated_backend, tmp_path):
        """VisionService + OpenCV 后端完整链路。"""
        from embodied_agent.config import AppConfig
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.transform.coordinate import CoordinateTransform
        from embodied_agent.vision.service import VisionService, WorldState

        cfg = AppConfig(_env_file=None)
        transform = CoordinateTransform(cfg)
        world = WorldState()
        svc = VisionService(vm=None, transform=transform, world=world, backend=calibrated_backend)

        # 写一张测试图
        img = make_calibration_image(center=(320, 240))
        img_path = tmp_path / "svc_test.jpeg"
        cv2.imwrite(str(img_path), img)

        # monkey-patch backend 的 image 读取
        calibrated_backend._latest_image = lambda: str(img_path)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        block = await svc.find_block("RED", pose, waypoint="source_area_obs")

        assert block is not None
        assert block.color == "RED"
        assert block.world_frame is True
        # 世界坐标（mm）
        assert abs(block.x - 160.0) < 5.0
        assert abs(block.y - 120.0) < 5.0

    @pytest.mark.asyncio
    async def test_smoke_no_target_returns_none(self, calibrated_backend, tmp_path):
        """无目标时 find_block 返回 None。"""
        from embodied_agent.config import AppConfig
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.transform.coordinate import CoordinateTransform
        from embodied_agent.vision.service import VisionService, WorldState

        cfg = AppConfig(_env_file=None)
        transform = CoordinateTransform(cfg)
        world = WorldState()
        svc = VisionService(vm=None, transform=transform, world=world, backend=calibrated_backend)

        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img_path = tmp_path / "empty.jpeg"
        cv2.imwrite(str(img_path), img)
        calibrated_backend._latest_image = lambda: str(img_path)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        block = await svc.find_block("RED", pose, waypoint="source_area_obs")
        assert block is None
