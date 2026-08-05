"""ticket-04: 九点标定流程 + 持久化精度测试。"""

from __future__ import annotations

import numpy as np
import pytest

from embodied_agent.robot.pose import RobotPose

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
        """新语义：有矩阵即已标定（比赛现场能用先顶着）；误差 >3px 仅标记警示。"""
        from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel.from_matrix(np.eye(3), reprojection_error=5.0)
        assert model.is_calibrated
        stored = HomographyCatalog(tmp_path).publish(
            LayerDraft(
                LayerRef(LayerScope("bad"), "default"),
                model,
                anchor_z=0.0,
                calibration_pose=RobotPose(z=0.15),
            )
        )
        assert stored.error_excessive


class TestCatalogRoundtrip:
    """标定层目录的持久化往返一致性。"""

    def test_roundtrip_matrix_identical(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        pairs = [
            ((float(i * 50), float(j * 50)), (float(i * 5), float(j * 5))) for i in range(1, 8) for j in range(1, 6)
        ]
        model.calibrate(pairs)
        catalog = HomographyCatalog(tmp_path)
        ref = LayerRef(LayerScope("source_area_obs"), "default")
        catalog.publish(
            LayerDraft(
                ref,
                model,
                anchor_z=0.0,
                calibration_pose=RobotPose(z=0.15),
                calibrated_at="2026-07-26T14:30:00",
            )
        )

        loaded = catalog.inspect("source_area_obs").scope().resolve("default")
        assert np.allclose(model.matrix, loaded.model.matrix, atol=1e-10)
        assert loaded.point_count == model.point_count
        assert abs(loaded.reprojection_error - model.reprojection_error) < 0.001
        assert loaded.calibrated_at == "2026-07-26T14:30:00"

    def test_inspect_nonexistent_returns_empty_scope(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog

        assert HomographyCatalog(tmp_path).inspect("missing").scope().default is None

    def test_republish_overwrites_layer(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        catalog = HomographyCatalog(tmp_path)
        ref = LayerRef(LayerScope("overwrite_test"), "default")
        pairs1 = [
            ((float(i * 80), float(j * 80)), (float(i * 8), float(j * 8))) for i in range(1, 7) for j in range(1, 6)
        ]
        model.calibrate(pairs1)
        catalog.publish(LayerDraft(ref, model, anchor_z=0.0, calibration_pose=RobotPose(z=0.15)))
        old_matrix = model.matrix

        pairs2 = [
            ((float(i * 80), float(j * 80)), (float(i * 16), float(j * 16))) for i in range(1, 7) for j in range(1, 6)
        ]
        model.calibrate(pairs2)
        catalog.publish(LayerDraft(ref, model, anchor_z=0.0, calibration_pose=RobotPose(z=0.15)))

        assert not np.allclose(old_matrix, model.matrix)
        loaded = catalog.inspect("overwrite_test").scope().resolve("default")
        assert np.allclose(loaded.model.matrix, model.matrix)
