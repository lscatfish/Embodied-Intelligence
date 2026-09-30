# SPDX-License-Identifier: Apache-2.0
"""标定 pose 持久化测试（#590 全局相机模型）。"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")


class TestCalibrationPosePersistence:
    """标定 pose 持久化。"""

    def test_save_load_calibration_pose(self, tmp_path):
        from camera_model_testkit import flange_pose, publish_synthetic_model

        from embodied_agent.camera.store import CameraModelStore

        store = CameraModelStore(tmp_path / "camera_model.json")
        publish_synthetic_model(store)
        loaded = store.load()
        assert loaded is not None
        # 全局模型标定 pose = reference_pose（拍照基准位姿），经 store 往返后保持
        pose = loaded.model.reference_pose
        ref = flange_pose()
        assert pose.x == pytest.approx(ref.x)
        assert pose.y == pytest.approx(ref.y)
        assert pose.z == pytest.approx(ref.z)
