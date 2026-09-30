# SPDX-License-Identifier: Apache-2.0
"""ticket-04: 九点标定流程 + 持久化精度测试。"""

from __future__ import annotations

import numpy as np
import pytest

from robot_protocol.pose import RobotPose

cv2 = pytest.importorskip("cv2")


class TestCalibratePrecision:
    """标定精度验证。"""

    def _make_ideal_pairs(self, n: int = 36) -> list:
        """生成理想点对（无噪声）：像素 → 世界坐标（简单缩放 0.1mm/px）。"""
        rng = np.random.default_rng(123)
        pairs = []
        for _ in range(n):
            u = rng.uniform(50, 590)
            v = rng.uniform(50, 430)
            x_mm = u * 0.1
            y_mm = v * 0.1
            pairs.append(((u, v), (x_mm, y_mm)))
        return pairs

    def test_calibrate_ideal_pairs_transform_error(self):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        pairs = self._make_ideal_pairs(36)
        reproj = model.calibrate(pairs)

        assert reproj < 0.01  # 理想点对，重投影误差极小

        # 验证 transform 精度
        for (u, v), (x_expected, y_expected) in pairs[:5]:
            x, y = model.transform(u, v)
            assert abs(x - x_expected) < 0.01
            assert abs(y - y_expected) < 0.01

    def test_inverse_transform_round_trip(self):
        """单应逆映射：transform → inverse_transform 回到原像素（掉色预期区域反投影依赖）。"""
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        pairs = self._make_ideal_pairs(36)
        model.calibrate(pairs)

        for (u, v), _ in pairs[:5]:
            x_mm, y_mm = model.transform(u, v)
            u2, v2 = model.inverse_transform(x_mm, y_mm)
            assert abs(u2 - u) < 0.01
            assert abs(v2 - v) < 0.01

    def test_calibrate_noisy_pairs_reproj_in_range(self):
        from embodied_agent.vision.opencv.homography import HomographyModel

        rng = np.random.default_rng(456)
        pairs = []
        for _ in range(36):
            u = rng.uniform(50, 590)
            v = rng.uniform(50, 430)
            # 加 ±1px 噪声到像素坐标
            u_noisy = u + rng.uniform(-1, 1)
            v_noisy = v + rng.uniform(-1, 1)
            pairs.append(((u_noisy, v_noisy), (u * 0.1, v * 0.1)))

        model = HomographyModel()
        reproj = model.calibrate(pairs)

        assert reproj < 2.0  # ±1px 噪声下重投影误差应 <2px
        assert model.is_calibrated

    def test_reproj_over_threshold_still_calibrated_but_flagged(self, tmp_path):
        """新语义：有全局相机模型即已标定（比赛现场能用先顶着）；高重投影误差仅警示不阻断。"""
        from embodied_agent.camera.model import CameraModelQuality, GlobalCameraModel
        from embodied_agent.camera.store import CameraModelStore, PlaneArchives

        model = GlobalCameraModel(
            focal_px=1108.5,
            principal_u=640.0,
            principal_v=480.0,
            distortion=(0.0, 0.0, 0.0, 0.0),
            h1=(1.0, 0.0, 0.0),
            h2=(0.0, 1.0, 0.0),
            h3_ref=(0.0, 0.0, 1.0),
            w=(0.0, 0.0, 0.0),
            reference_pose=RobotPose(0.3, -0.25, 0.6, 1.0, 0.0, 0.0, 0.0),
            anchor_touch_z=0.36,
            quality=CameraModelQuality(5.0, 0.2, 27, 3),  # 重投影误差 5px：仍标定，仅警示
        )
        store = CameraModelStore(tmp_path / "camera_model.json")
        store.publish(model, plane_archives=PlaneArchives(slot_floor_touch_z=0.33, table_touch_z=0.12))
        loaded = store.load()
        assert loaded is not None  # 高误差模型仍可加载（已标定，质量指标在 status 展示）
        assert loaded.model.quality.reprojection_error_px == pytest.approx(5.0)
