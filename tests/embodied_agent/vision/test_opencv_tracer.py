# SPDX-License-Identifier: Apache-2.0
"""ticket-02: Tracer bullet — 红色块检测 → 世界坐标端到端。"""

from __future__ import annotations

import math

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import ANCHOR_TOUCH, consistent_detection, flange_pose  # noqa: E402
from color_testkit import EN_RED  # noqa: E402

from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402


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


def make_block_image(corners_px: list[tuple[float, float]]) -> np.ndarray:
    """在合成投影角点处绘制 30mm 红色方块（与合成模型自洽）。"""
    img = np.zeros((960, 1280, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = np.array([(px[0], px[1]) for px in corners_px], dtype=np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    return img


class TestColorDetector:
    """detector.py 单元测试：合成图像 → 像素坐标。"""

    def test_detect_red_block_angle(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_red_block_image(center=(320, 240), size_px=60, angle_deg=30.0)
        results = detector.detect(img, EN_RED)

        assert len(results) == 1
        # 正方形有 90° 对称性：minAreaRect 可能返回 30° 或 -60°（等价）
        angle = results[0]["angle_deg"]
        assert abs(angle - 30.0) < 3.0 or abs(angle - (-60.0)) < 3.0

    def test_detect_returns_four_corners(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_red_block_image(center=(320, 240), size_px=60)
        results = detector.detect(img, EN_RED)

        assert len(results[0]["corners_px"]) == 4

    def test_detect_no_target_returns_empty(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = np.zeros((480, 640, 3), dtype=np.uint8)  # 纯黑
        results = detector.detect(img, EN_RED)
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
            (
                cx + r * math.cos(math.radians(angle_deg + 45 + 90 * k)),
                cy + r * math.sin(math.radians(angle_deg + 45 + 90 * k)),
            )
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

    def test_transform_angle_matches_legacy_inline(self):
        """非边界输入上与旧内联实现（_fold_square_angle + 内联 4θ）逐位等价（issue #386）。

        唯一允许的偏差是吸附带：旧实现无吸附，新实现在 ±45°/0° 边界 ±1e-9° 内
        落到吸附值；吸附带外两者必须逐位相等（==）。
        """

        def legacy_fold(angle_deg: float) -> float:
            return (angle_deg + 45.0) % 90.0 - 45.0

        def legacy_transform_angle(model, corners_px):
            world_pts = [model.transform(u, v) for u, v in corners_px]
            edge1 = (
                (world_pts[1][0] - world_pts[0][0]) - (world_pts[3][0] - world_pts[2][0]),
                (world_pts[1][1] - world_pts[0][1]) - (world_pts[3][1] - world_pts[2][1]),
            )
            edge2 = (
                (world_pts[2][0] - world_pts[1][0]) - (world_pts[0][0] - world_pts[3][0]),
                (world_pts[2][1] - world_pts[1][1]) - (world_pts[0][1] - world_pts[3][1]),
            )
            a1 = legacy_fold(math.degrees(math.atan2(edge1[1], edge1[0])))
            a2 = legacy_fold(math.degrees(math.atan2(edge2[1], edge2[0])))
            s = math.sin(math.radians(4 * a1)) + math.sin(math.radians(4 * a2))
            c = math.cos(math.radians(4 * a1)) + math.cos(math.radians(4 * a2))
            return legacy_fold(math.degrees(math.atan2(s, c)) / 4.0)

        model = self._make_simple_model()
        for actual in range(0, 360):
            for start in range(4):
                corners = self._square_corners((320, 240), 60, float(actual), start_corner=start)
                new = model.transform_angle(corners)
                legacy = legacy_transform_angle(model, corners)
                in_snap_band = abs(legacy) < 1e-6 or abs(abs(legacy) - 45.0) < 1e-6
                if in_snap_band:
                    continue  # 吸附带是 #386 显式声明的唯一语义变化点，不参与逐位比较
                # 统一折叠的 fmod+修正 与旧 % 在负被除数路径的结合律舍入可产生
                # ulp 级差异（全量扫描实测 ≤1.5e-14°），远在所有下游阈值（≥1.5°）
                # 之下且不等于任何吸附行为；除此之外两者必须逐位相等
                assert new == legacy or abs(new - legacy) < 1e-12, f"actual={actual} start={start}: {new} != {legacy}"

    def test_not_calibrated_raises(self):
        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel()
        with pytest.raises(RuntimeError, match="未标定"):
            model.transform(100, 100)


class TestOpenCVDetectBackend:
    """端到端：合成图像 → detect() → 世界坐标。"""

    @pytest.fixture
    def backend_with_model(self, tmp_path):
        """OpenCVDetectBackend + 合成全局相机模型（隔离真实颜色档案）。"""
        from camera_model_testkit import build_backend

        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        _store, backend, _archives = build_backend(
            tmp_path,
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        )
        return backend

    @pytest.mark.asyncio
    async def test_detect_with_evidence_uses_same_image(self, backend_with_model, tmp_path):
        image_path = tmp_path / "00_evidence.jpeg"
        det = consistent_detection((0.42, -0.28), plane_touch_z=ANCHOR_TOUCH, pose=flange_pose())
        cv2.imwrite(str(image_path), make_block_image(det["corners_px"]))

        batch = await backend_with_model.detect_with_evidence(
            EN_RED,
            SOURCE_AREA_OBS,
            flange_pose(),
        )

        assert batch.image_path == str(image_path)
        assert len(batch.objects) == len(batch.detections) == 1
        # 像素中心 = 合成投影中心（允许检测亚像素偏移）
        assert batch.detections[0]["center_u"] == pytest.approx(det["center_u"], abs=3)
        assert len(batch.detections[0]["corners_px"]) == 4

    @pytest.mark.asyncio
    async def test_detect_no_target_returns_empty(self, backend_with_model, tmp_path):
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        cv2.imwrite(str(tmp_path / "00_empty.jpeg"), img)

        results = await backend_with_model.detect(EN_RED, SOURCE_AREA_OBS, flange_pose())
        assert results == []

    @pytest.mark.asyncio
    async def test_estimate_out_of_range_detection_kept_detections_aligned_with_objects(
        self, backend_with_model, tmp_path
    ):
        """估高越界跳过时 detections 与 objects 逐索引同源（issue #673 回归锁）。

        场景：两个 30mm 自洽方块 + 一个超大红色 blob（面积与 30mm 尺寸先验矛盾，
        estimate_plane_touch_z 二分越界 ValueError → 该检测被跳过不解算）。
        生产不变量：被跳过的检测不同时保留其像素 dict——
        ``batch.detections[i]`` 恒为 ``batch.objects[i]`` 的同源检测
        （消费方按此做 strict zip / 像素映射，如 gui 权威校核与落槽测量）。
        回退成「detections 全量返回」的实现时 len 不等即红；错位配对时
        逐对 transform 反解不吻合即红。
        """
        pose = flange_pose()
        valid_worlds = [(0.42, -0.28), (0.34, -0.30)]
        oversized_world = (0.55, -0.20)
        valid_dets = [consistent_detection(world, plane_touch_z=ANCHOR_TOUCH, pose=pose) for world in valid_worlds]
        # 160mm 视觉边长 ≈ 28 倍于 30mm 先验的面积：可解释平面高度区间
        # [anchor−0.60, anchor+0.35] 内任何高度下世界面积都 ≥ 先验 →
        # estimate_plane_touch_z 二分越界显式 ValueError（不静默夹取）→ 该检测跳过不解算
        oversized_det = consistent_detection(oversized_world, plane_touch_z=ANCHOR_TOUCH, pose=pose, size_mm=160.0)

        img = np.zeros((960, 1280, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        for det in [*valid_dets, oversized_det]:
            box = np.array([(px[0], px[1]) for px in det["corners_px"]], dtype=np.int32)
            cv2.fillPoly(img, [box], (0, 0, 220))
        cv2.imwrite(str(tmp_path / "00_mixed.jpeg"), img)

        batch = await backend_with_model.detect_with_evidence(EN_RED, SOURCE_AREA_OBS, pose)

        # 越界 blob 被跳过：objects 与 detections 同为 2（回退实现 detections 为 3）
        assert len(batch.objects) == len(batch.detections) == 2
        # 幸存像素 = 两个自洽方块（blob 不在幸存集）
        surviving_centers = [(det["center_u"], det["center_v"]) for det in batch.detections]
        for det in valid_dets:
            assert any(
                abs(center[0] - det["center_u"]) < 3 and abs(center[1] - det["center_v"]) < 3
                for center in surviving_centers
            )
        # 逐索引同源：detections[i] 的像素经生产模型反解 = objects[i] 的世界坐标
        # （错位配对时反解落在别的方块位置，即红）
        model = backend_with_model.stored_model().model
        for obj, det in zip(batch.objects, batch.detections, strict=True):
            x_mm, y_mm = model.transform(det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=obj.z)
            assert (x_mm / 1000.0, y_mm / 1000.0) == pytest.approx((obj.x, obj.y), abs=1e-6)
