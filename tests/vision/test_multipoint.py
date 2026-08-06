"""标定 pose 持久化测试。"""

from __future__ import annotations

import pytest

from embodied_agent.robot.pose import RobotPose

cv2 = pytest.importorskip("cv2")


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
