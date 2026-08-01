"""ticket-04: 九点标定流程 + 持久化精度测试。"""

from __future__ import annotations

import numpy as np
import pytest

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

        model = HomographyModel(waypoint="test")
        pairs = self._make_ideal_pairs(36)
        reproj = model.calibrate(pairs)

        assert reproj < 0.01  # 理想点对，重投影误差极小

        # 验证 transform 精度
        for (u, v), (x_expected, y_expected) in pairs[:5]:
            x, y = model.transform(u, v)
            assert abs(x - x_expected) < 0.01
            assert abs(y - y_expected) < 0.01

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

        model = HomographyModel(waypoint="noisy")
        reproj = model.calibrate(pairs)

        assert reproj < 2.0  # ±1px 噪声下重投影误差应 <2px
        assert model.is_calibrated

    def test_reproj_over_threshold_still_calibrated_but_flagged(self):
        """新语义：有矩阵即已标定（比赛现场能用先顶着）；误差 >3px 仅标记警示。"""
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="bad")
        model._matrix = np.eye(3)
        model._reproj_error = 5.0  # 超过 3px 警示阈值
        assert model.is_calibrated
        assert model.error_excessive


class TestSaveLoadRoundtrip:
    """save/load 往返一致性。"""

    def test_roundtrip_matrix_identical(self, tmp_path):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="source_area_obs", anchor_z=0.0)
        pairs = [
            ((float(i * 50), float(j * 50)), (float(i * 5), float(j * 5))) for i in range(1, 8) for j in range(1, 6)
        ]
        model.calibrate(pairs)
        model._calibrated_at = "2026-07-26T14:30:00"
        model.save(base_dir=tmp_path)

        loaded = HomographyModel(waypoint="source_area_obs")
        assert loaded.load(base_dir=tmp_path) is True
        assert np.allclose(model._matrix, loaded._matrix, atol=1e-10)
        assert loaded._point_count == model._point_count
        assert abs(loaded._reproj_error - model._reproj_error) < 0.001

    def test_load_nonexistent_returns_false(self, tmp_path):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="missing")
        assert model.load(base_dir=tmp_path) is False
        assert not model.is_calibrated

    def test_recalibrate_overwrites(self, tmp_path):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="overwrite_test")
        pairs1 = [
            ((float(i * 80), float(j * 80)), (float(i * 8), float(j * 8))) for i in range(1, 7) for j in range(1, 6)
        ]
        model.calibrate(pairs1)
        model.save(base_dir=tmp_path)
        old_matrix = model._matrix.copy()

        # 重新标定（不同缩放）
        pairs2 = [
            ((float(i * 80), float(j * 80)), (float(i * 16), float(j * 16))) for i in range(1, 7) for j in range(1, 6)
        ]
        model.calibrate(pairs2)
        model.save(base_dir=tmp_path)

        assert not np.allclose(old_matrix, model._matrix)

        # 加载后应为新矩阵
        loaded = HomographyModel(waypoint="overwrite_test")
        loaded.load(base_dir=tmp_path)
        assert np.allclose(loaded._matrix, model._matrix)
