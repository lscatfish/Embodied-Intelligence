# SPDX-License-Identifier: Apache-2.0
"""ticket-02: Tracer bullet — 红色块检测 → 世界坐标端到端。"""

from __future__ import annotations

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


# 注：HomographyModel（旧单应纯数学模型，九点标定遗物）已随孤儿退役整体删除——
# 生产消费方为零；其规范角数学锁（issue #261 的 mod-90 折叠 + w/h 跳变不变性族）
# 已下沉 tests/robot_protocol/test_placement_math.py 直锁底座原语。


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
