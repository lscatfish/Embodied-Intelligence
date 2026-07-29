"""检测器 profile 模式：标定档案（HSV 范围并集 + 面积窗口）驱动检测；缺省行为不变。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402


def hsv_block_image(
    hsv: tuple[int, int, int],
    center: tuple[int, int] = (320, 240),
    size_px: int = 60,
    img_size: tuple[int, int] = (640, 480),
    extra_blocks: list[tuple[tuple[int, int, int], tuple[int, int], int]] | None = None,
) -> np.ndarray:
    """灰底 + 指定 HSV 方块；extra_blocks: [(hsv, center, size_px), ...] 追加干扰块。"""
    img = np.zeros((img_size[1], img_size[0], 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    blocks = [(hsv, center, size_px)] + (extra_blocks or [])
    for hsv_i, (cx, cy), size in blocks:
        px = np.uint8([[hsv_i]])
        bgr = tuple(int(v) for v in cv2.cvtColor(px, cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (cx - size // 2, cy - size // 2), (cx + size // 2, cy + size // 2), bgr, -1)
    return img


def profile(ranges: list[dict], area: tuple[float, float]) -> dict:
    return {"ranges": ranges, "area": area}


class TestProfileMode:
    def test_in_range_detected(self):
        """标定范围内的色块正常检出。"""
        img = hsv_block_image((23, 190, 180))  # 橙
        det = ColorDetector()
        p = profile([{"H": (18, 28), "S": (160, 220), "V": (150, 210)}], area=(1000, 12000))
        results = det.detect(img, "ORANGE", profile=p)
        assert len(results) == 1
        assert abs(results[0]["center_u"] - 320) < 3

    def test_hue_outside_profile_filtered(self):
        """默认阈值能罩住但档案范围外的色块被过滤（色相漂移防护）。"""
        # H=4 的"紫块漂移成近红"案例：默认 RED 阈值会检出，档案（紫 150-165）不应检出
        img = hsv_block_image((4, 210, 120))
        det = ColorDetector()
        assert len(det.detect(img, "RED")) == 1  # 默认模式确实会误检
        p = profile([{"H": (150, 165), "S": (80, 255), "V": (40, 255)}], area=(1000, 12000))
        assert det.detect(img, "PURPLE", profile=p) == []

    def test_area_window_kills_fragments(self):
        """面积窗口：小碎片与超大区域都被滤掉，只留真块。"""
        img = hsv_block_image(
            (107, 180, 128),  # 蓝真块 60px
            extra_blocks=[
                ((107, 180, 128), (100, 100), 12),  # 同色碎片
                ((107, 180, 128), (540, 400), 200),  # 同色超大
            ],
        )
        det = ColorDetector()
        p = profile([{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=(1080, 10800))
        results = det.detect(img, "BLUE", profile=p)
        assert len(results) == 1
        assert abs(results[0]["area"] - 60 * 60) < 60 * 60 * 0.15

    def test_red_dual_ranges(self):
        """档案双段（红色跨界）两段都生效。"""
        img = hsv_block_image(
            (2, 220, 200),
            center=(200, 240),
            extra_blocks=[((177, 220, 200), (460, 240), 60)],
        )
        det = ColorDetector()
        p = profile(
            [
                {"H": (0, 8), "S": (190, 255), "V": (170, 230)},
                {"H": (172, 179), "S": (190, 255), "V": (170, 230)},
            ],
            area=(1000, 12000),
        )
        results = det.detect(img, "RED", profile=p)
        assert len(results) == 2

    def test_default_mode_unchanged_without_profile(self):
        """不传 profile：行为与现状一致（默认阈值 + 默认面积规则）。"""
        img = hsv_block_image((0, 0, 0))  # 黑块（不应被任何颜色检出）
        det = ColorDetector()
        assert det.detect(img, "RED") == []
        img2 = hsv_block_image((60, 200, 200))  # 绿
        assert len(det.detect(img2, "GREEN")) == 1
