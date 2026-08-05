"""ticket-02: Tracer bullet — 红色块检测 → 世界坐标端到端。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from embodied_agent.robot.pose import RobotPose

cv2 = pytest.importorskip("cv2")


def make_red_block_image(
    center: tuple[int, int] = (320, 240),
    size_px: int = 60,
    angle_deg: float = 0.0,
    img_size: tuple[int, int] = (640, 480),
) -> np.ndarray:
    """生成带红色方块的合成图像（模拟 30mm 物块）。"""
    img = np.zeros((img_size[1], img_size[0], 3), dtype=np.uint8)
    img[:] = (40, 40, 40)  # 深灰背景

    rect = ((center[0], center[1]), (size_px, size_px), angle_deg)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))  # BGR 红色
    return img


class TestColorDetector:
    """detector.py 单元测试：合成图像 → 像素坐标。"""

    def test_detect_red_block_center(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_red_block_image(center=(320, 240), size_px=60)
        results = detector.detect(img, "RED")

        assert len(results) == 1
        r = results[0]
        assert abs(r["center_u"] - 320) < 3
        assert abs(r["center_v"] - 240) < 3

    def test_detect_red_block_angle(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_red_block_image(center=(320, 240), size_px=60, angle_deg=30.0)
        results = detector.detect(img, "RED")

        assert len(results) == 1
        # 正方形有 90° 对称性：minAreaRect 可能返回 30° 或 -60°（等价）
        angle = results[0]["angle_deg"]
        assert abs(angle - 30.0) < 3.0 or abs(angle - (-60.0)) < 3.0

    def test_detect_returns_four_corners(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_red_block_image(center=(320, 240), size_px=60)
        results = detector.detect(img, "RED")

        assert len(results[0]["corners_px"]) == 4

    def test_detect_no_target_returns_empty(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = np.zeros((480, 640, 3), dtype=np.uint8)  # 纯黑
        results = detector.detect(img, "RED")
        assert results == []


class TestHomographyModel:
    """homography.py 单元测试：像素 → 世界坐标。"""

    def _make_simple_model(self):
        """创建简单缩放 homography（1px = 0.1mm）。"""
        from embodied_agent.vision.opencv.homography import HomographyModel

        # 简单缩放矩阵：x_mm = u * 0.1, y_mm = v * 0.1
        matrix = np.array([[0.1, 0, 0], [0, 0.1, 0], [0, 0, 1]], dtype=np.float64)
        return HomographyModel.from_matrix(matrix)

    def test_transform_center(self):
        model = self._make_simple_model()
        x, y = model.transform(320, 240)
        assert abs(x - 32.0) < 0.01
        assert abs(y - 24.0) < 0.01

    def test_transform_angle_axis_aligned(self):
        model = self._make_simple_model()
        # 正方形角点（无旋转）：规范角必须输出 0（不再容许 90° 等价读数）
        corners = [(300, 220), (360, 220), (360, 280), (300, 280)]
        angle = model.transform_angle(corners)
        assert abs(angle) < 1e-6

    # ─── 规范角（issue #261）：mod 90 折叠 + w/h 跳变不变性 ───

    @staticmethod
    def _square_corners(center, side, angle_deg, start_corner=0):
        """旋转正方形的 4 角点（角点绕圈排序）。

        start_corner 平移角点起点，模拟 minAreaRect w/h 交换后"第一条边"跳 90°。
        """
        cx, cy = center
        r = side / 2
        pts = [
            (cx + r * math.cos(math.radians(angle_deg + 45 + 90 * k)), cy + r * math.sin(math.radians(angle_deg + 45 + 90 * k)))
            for k in range(4)
        ]
        return pts[start_corner:] + pts[:start_corner]

    def test_transform_angle_wh_flip_invariant(self):
        """w/h 交换（角点起点平移一格 = 第一条边跳 90°）输出必须不变——掷硬币被消灭。"""
        model = self._make_simple_model()
        for angle in (0.0, 15.0, 30.0, 44.0, -20.0, -44.0):
            base = model.transform_angle(self._square_corners((320, 240), 60, angle, start_corner=0))
            for start in (1, 2, 3):
                flipped = model.transform_angle(self._square_corners((320, 240), 60, angle, start_corner=start))
                assert abs(flipped - base) < 1e-6, f"angle={angle} start={start}: {flipped} != {base}"

    def test_transform_angle_canonical_value(self):
        """规范角 = 真实转角折到 [-45, 45)：30°→30、100°→10、-50°→40。"""
        model = self._make_simple_model()
        cases = [(30.0, 30.0), (100.0, 10.0), (-50.0, 40.0), (170.0, -10.0)]
        for actual, expected in cases:
            angle = model.transform_angle(self._square_corners((320, 240), 60, actual))
            assert abs(angle - expected) < 1e-6, f"actual={actual}: {angle} != {expected}"

    def test_transform_angle_output_range(self):
        """任意转角、任意角点起点：输出恒在 [-45, 45)。"""
        model = self._make_simple_model()
        for actual in range(0, 360, 7):
            for start in range(4):
                angle = model.transform_angle(self._square_corners((320, 240), 60, float(actual), start_corner=start))
                assert -45.0 <= angle < 45.0, f"actual={actual} start={start}: {angle} 越界"

    def test_transform_angle_noise_robust(self):
        """角点 ±0.5px 噪声下：输出贴近真值且 w/h 翻转差远小于 90° 跳变。"""
        model = self._make_simple_model()
        rng = np.random.default_rng(42)
        for actual in (10.0, 38.0):
            diffs = []
            for _ in range(20):
                jitter = rng.uniform(-0.5, 0.5, size=(4, 2))
                corners0 = [tuple(p) for p in np.array(self._square_corners((320, 240), 60, actual)) + jitter]
                corners1 = corners0[1:] + corners0[:1]  # 同一组含噪角点平移起点
                a0 = model.transform_angle(corners0)
                a1 = model.transform_angle(corners1)
                assert abs(a0 - actual) < 1.0
                diffs.append(abs(a1 - a0))
            assert max(diffs) < 1.0, f"actual={actual}: 翻转差 {max(diffs)}°"

    def test_not_calibrated_raises(self):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        with pytest.raises(RuntimeError, match="未标定"):
            model.transform(100, 100)


class TestOpenCVDetectBackend:
    """端到端：合成图像 → detect() → 世界坐标。"""

    @pytest.fixture
    def backend_with_identity_homography(self, tmp_path):
        """OpenCVDetectBackend + 简单缩放 homography。"""
        from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel.from_matrix(
            np.array([[0.1, 0, 0], [0, 0.1, 0], [0, 0, 1]], dtype=np.float64)
        )
        catalog = HomographyCatalog(tmp_path / "homography")
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope("source_area_obs"), "default"),
                model,
                anchor_z=0.0,
                calibration_pose=RobotPose(x=0.0, y=0.0, z=0.15, qw=1.0),
            )
        )

        backend = OpenCVDetectBackend(
            calibrations=catalog.inventory(),
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),  # 隔离真实标定数据
            catalog=catalog,
        )
        return backend

    @pytest.mark.asyncio
    async def test_detect_red_returns_world_coords(self, backend_with_identity_homography, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        img = make_red_block_image(center=(320, 240), size_px=60)
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), img)  # 00_*.jpeg 供 _latest_image 取用

        pose = RobotPose(x=0.0, y=0.0, z=0.15, qw=1.0)
        results = await backend_with_identity_homography.detect("RED", "source_area_obs", pose)

        assert len(results) == 1
        obj = results[0]
        assert abs(obj.x - 0.032) < 0.001  # 32mm → 0.032m（绝对坐标米）
        assert abs(obj.y - 0.024) < 0.001  # 24mm → 0.024m

    @pytest.mark.asyncio
    async def test_detect_with_evidence_uses_same_image(self, backend_with_identity_homography, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        image_path = tmp_path / "00_evidence.jpeg"
        cv2.imwrite(str(image_path), make_red_block_image(center=(320, 240), size_px=60))
        pose = RobotPose(x=0.0, y=0.0, z=0.15, qw=1.0)

        batch = await backend_with_identity_homography.detect_with_evidence(
            "RED",
            "source_area_obs",
            pose,
        )

        assert batch.image_path == str(image_path)
        assert len(batch.objects) == len(batch.detections) == 1
        assert batch.detections[0]["center_u"] == pytest.approx(320, abs=2)
        assert len(batch.detections[0]["corners_px"]) == 4

    @pytest.mark.asyncio
    async def test_detect_no_target_returns_empty(self, backend_with_identity_homography, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        img = np.zeros((480, 640, 3), dtype=np.uint8)
        cv2.imwrite(str(tmp_path / "00_empty.jpeg"), img)

        pose = RobotPose(x=0.0, y=0.0, z=0.15, qw=1.0)
        results = await backend_with_identity_homography.detect("RED", "source_area_obs", pose)
        assert results == []
