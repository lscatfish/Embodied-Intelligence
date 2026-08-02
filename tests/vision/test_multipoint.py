"""多点采样 + 位移补偿测试。"""

from __future__ import annotations

import pytest

from embodied_agent.robot.pose import RobotPose

cv2 = pytest.importorskip("cv2")


class TestMultiPointAveraging:
    """K 点采样取平均。"""

    @pytest.mark.asyncio
    async def test_three_point_average(self, tmp_path):
        """3 点采样：同一目标在 3 个位置检测 → 平均后精度更高。"""
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        backend = OpenCVDetectBackend(image_dir=str(tmp_path), base_dir=tmp_path / "homography")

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
        from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        pairs = [
            ((float(i * 80), float(j * 80)), (float(i * 8), float(j * 8))) for i in range(1, 7) for j in range(1, 6)
        ]
        model.calibrate(pairs)
        catalog = HomographyCatalog(tmp_path)
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope("test_obs"), "default"),
                model,
                anchor_z=0.0,
                calibration_pose=RobotPose(x=0.350, y=0.120, z=0.150, qw=1.0),
            )
        )

        loaded = catalog.inspect("test_obs").scope().resolve("default")
        assert loaded.calibration_pose == RobotPose(x=0.350, y=0.120, z=0.150, qw=1.0)
