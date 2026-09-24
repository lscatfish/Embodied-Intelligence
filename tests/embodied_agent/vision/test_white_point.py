# SPDX-License-Identifier: Apache-2.0
"""参照白点逐帧归一（ADR 0031）：暖色偏中和 / 无纸恒等 / 跨帧色稳定。"""

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.white_point import normalize_white_point  # noqa: E402


def _scene(paper_bgr: tuple[int, int, int], block_bgr: tuple[int, int, int] = (0, 180, 0)) -> np.ndarray:
    """白纸底 + 绿块（默认 block 为纯绿）。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = paper_bgr
    cv2.rectangle(img, (290, 210), (350, 270), block_bgr, -1)
    return img


def _block_hsv(img: np.ndarray) -> tuple[int, int, int]:
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    pixels = hsv[220:260, 300:340].reshape(-1, 3)
    return tuple(int(v) for v in np.median(pixels, axis=0))


def _paper_bgr(img: np.ndarray) -> tuple[int, int, int]:
    pixels = img[20:60, 20:60].reshape(-1, 3)
    return tuple(int(v) for v in np.median(pixels, axis=0))


class TestNormalizeWhitePoint:
    def test_warm_cast_neutralized(self):
        """暖色偏纸（R 偏高）归一后三通道拉平到参照亮度，色偏基本消除。"""
        img = _scene((200, 215, 235))
        b, g, r = _paper_bgr(normalize_white_point(img))
        assert abs(b - r) <= 6, f"归一后纸仍偏色 B={b} R={r}"
        assert abs(g - 220) <= 8

    def test_no_paper_identity(self):
        """深灰场景无纸像素：原样返回（恒等），不硬归一。"""
        img = np.full((480, 640, 3), (40, 40, 40), dtype=np.uint8)
        out = normalize_white_point(img)
        assert np.array_equal(out, img)

    def test_specular_patch_not_mistaken_as_paper(self):
        """小块高光斑（占帧 <1%）不得被当成参照纸。"""
        img = np.full((480, 640, 3), (60, 55, 50), dtype=np.uint8)
        cv2.rectangle(img, (300, 220), (340, 260), (255, 255, 255), -1)
        out = normalize_white_point(img)
        assert np.array_equal(out, img)

    def test_block_color_stable_across_casts(self):
        """同一基础场景施加两组成像增益（暖+亮 / 冷+暗，模拟自动曝光+白平衡
        联动的全帧通道缩放）——归一后块 HSV 差距收敛（2026-09-24 实机漂移
        ±10~20 DN 实测）。"""
        base = _scene((210, 218, 226)).astype(np.float32)
        warm = np.clip(base * (1.10, 1.02, 0.92), 0, 255).astype(np.uint8)
        cold = np.clip(base * (0.88, 0.95, 1.12), 0, 255).astype(np.uint8)
        before = max(abs(a - b) for a, b in zip(_block_hsv(warm), _block_hsv(cold), strict=True))
        after = max(
            abs(a - b)
            for a, b in zip(
                _block_hsv(normalize_white_point(warm)),
                _block_hsv(normalize_white_point(cold)),
                strict=True,
            )
        )
        assert after < before, f"归一后跨帧色差 {after} 未收敛（归一前 {before}）"
        assert after <= 12, f"归一后跨帧色差 {after} 仍超门"

    def test_gain_clamped_for_dark_scene(self):
        """暗场纸（V≈130）增益钳制在 _GAIN_CLAMP 内，不过激放大噪声。"""
        img = _scene((120, 125, 130))
        out = normalize_white_point(img)
        b, g, r = _paper_bgr(out)
        assert g <= int(130 * 1.8) + 2
