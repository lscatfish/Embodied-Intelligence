"""多点采样 + 位移补偿测试。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


class TestDisplacementCompensation:
    """相机 XY 平移后的位移补偿。"""

    def _make_model_with_pose(self):
        """创建已标定模型 + 记录标定 pose。"""
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="source_area_obs")
        # 简单缩放 H: pixel * 0.5 = mm
        model._matrix = np.array([[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]], dtype=np.float64)
        model._reproj_error = 0.5
        model.calibration_pose = (0.300, 0.100)  # 标定时机器人 XY (m)
        return model

    def test_no_displacement_when_at_calibration_pose(self):
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        from embodied_agent.vision.opencv.detector import ColorDetector

        model = self._make_model_with_pose()
        backend = OpenCVDetectBackend(models={"source_area_obs": model}, image_dir=".")

        # 像素 (320, 240) → H → (160mm, 120mm)，无位移补偿
        compensated = backend._compensate_displacement(160.0, 120.0, current_pose_xy=(0.300, 0.100), model=model)
        assert abs(compensated[0] - 160.0) < 0.01
        assert abs(compensated[1] - 120.0) < 0.01

    def test_displacement_compensation_positive(self):
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

        model = self._make_model_with_pose()
        backend = OpenCVDetectBackend(models={"source_area_obs": model}, image_dir=".")

        # 相机向右移了 50mm (0.05m)：世界坐标应加 50mm
        compensated = backend._compensate_displacement(160.0, 120.0, current_pose_xy=(0.350, 0.100), model=model)
        assert abs(compensated[0] - 210.0) < 0.01  # 160 + 50
        assert abs(compensated[1] - 120.0) < 0.01

    def test_displacement_compensation_both_axes(self):
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

        model = self._make_model_with_pose()
        backend = OpenCVDetectBackend(models={"source_area_obs": model}, image_dir=".")

        # 相机移了 (+30mm, -20mm)
        compensated = backend._compensate_displacement(160.0, 120.0, current_pose_xy=(0.330, 0.080), model=model)
        assert abs(compensated[0] - 190.0) < 0.01  # 160 + 30
        assert abs(compensated[1] - 100.0) < 0.01  # 120 - 20


class TestMultiPointAveraging:
    """K 点采样取平均。"""

    @pytest.mark.asyncio
    async def test_three_point_average(self, tmp_path):
        """3 点采样：同一目标在 3 个位置检测 → 平均后精度更高。"""
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        from embodied_agent.vision.opencv.detector import ColorDetector
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="source_area_obs")
        model._matrix = np.array([[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]], dtype=np.float64)
        model._reproj_error = 0.5
        model.calibration_pose = (0.300, 0.100)

        backend = OpenCVDetectBackend(models={"source_area_obs": model}, image_dir=str(tmp_path))

        # 模拟 3 次检测结果（有微小抖动）
        detections = [
            (160.5, 120.3),  # 第 1 点
            (159.8, 119.7),  # 第 2 点
            (160.2, 120.1),  # 第 3 点
        ]
        averaged = backend.average_detections(detections)
        assert abs(averaged[0] - 160.17) < 0.1
        assert abs(averaged[1] - 120.03) < 0.1


class TestCalibrationPosePersistence:
    """标定 pose 持久化。"""

    def test_save_load_calibration_pose(self, tmp_path):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="test_obs")
        pairs = [
            ((float(i * 80), float(j * 80)), (float(i * 8), float(j * 8))) for i in range(1, 7) for j in range(1, 6)
        ]
        model.calibrate(pairs)
        model.calibration_pose = (0.350, 0.120)
        model.save(base_dir=tmp_path)

        loaded = HomographyModel(waypoint="test_obs")
        loaded.load(base_dir=tmp_path)
        assert loaded.calibration_pose == (0.350, 0.120)
