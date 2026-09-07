# SPDX-License-Identifier: Apache-2.0
"""ticket-03: 全 9 色检测（#1812：六色 + 青/粉/棕）。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


from color_testkit import (  # noqa: E402
    COLORS_EN,
    EN_BLUE,
    EN_BROWN,
    EN_CYAN,
    EN_GREEN,
    EN_ORANGE,
    EN_PINK,
    EN_PURPLE,
    EN_RED,
    EN_YELLOW,
)


def make_color_block_image(
    color_bgr: tuple[int, int, int],
    center: tuple[int, int] = (320, 240),
    size_px: int = 60,
    angle_deg: float = 0.0,
    img_size: tuple[int, int] = (640, 480),
    noise: bool = False,
) -> np.ndarray:
    """生成带指定颜色方块的合成图像。"""
    img = np.zeros((img_size[1], img_size[0], 3), dtype=np.uint8)
    img[:] = (40, 40, 40)

    rect = ((center[0], center[1]), (size_px, size_px), angle_deg)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], color_bgr)

    if noise:
        noise_arr = np.random.default_rng(42).integers(-20, 20, img.shape, dtype=np.int16)
        img = np.clip(img.astype(np.int16) + noise_arr, 0, 255).astype(np.uint8)
    return img


# 九色 BGR 值（高饱和度；青/粉/棕取仿真渲染 RGB → BGR，#1812，对齐
# simulator/web/static/scene/entities.js COLOR_RGB）
COLORS_BGR = {
    EN_RED: (0, 0, 220),
    EN_ORANGE: (0, 130, 255),
    EN_YELLOW: (0, 255, 255),
    EN_GREEN: (0, 200, 0),
    EN_BLUE: (220, 100, 0),
    EN_PURPLE: (200, 0, 150),
    EN_CYAN: (255, 255, 0),  # rgb(0,255,255) → BGR
    EN_PINK: (180, 105, 255),  # rgb(255,105,180) → BGR（hot pink）
    EN_BROWN: (42, 42, 165),  # rgb(165,42,42) → BGR（CSS brown）
}


class TestAllNineColors:
    """9 种颜色各至少一个检测用例（#1812 追加三色：默认阈值工程初值可检出）。"""

    @pytest.mark.parametrize("color", list(COLORS_EN))
    def test_detect_color_center(self, color):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_color_block_image(COLORS_BGR[color], center=(300, 200))
        results = detector.detect(img, color)

        assert len(results) >= 1, f"{color} 未检测到目标"
        r = results[0]
        assert abs(r["center_u"] - 300) < 5, f"{color} center_u 偏差过大"
        assert abs(r["center_v"] - 200) < 5, f"{color} center_v 偏差过大"


class TestMultiTarget:
    """多目标场景。"""

    def test_two_red_blocks(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        # 两个红色块
        for cx, cy in [(160, 240), (480, 240)]:
            rect = ((cx, cy), (60, 60), 0)
            box = cv2.boxPoints(rect).astype(np.int32)
            cv2.fillPoly(img, [box], (0, 0, 220))

        results = detector.detect(img, EN_RED)
        assert len(results) == 2


class TestNoiseRobustness:
    """噪声鲁棒性。"""

    def test_detect_with_gaussian_noise(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_color_block_image((0, 0, 220), noise=True)
        results = detector.detect(img, EN_RED)
        assert len(results) >= 1
        assert abs(results[0]["center_u"] - 320) < 5
