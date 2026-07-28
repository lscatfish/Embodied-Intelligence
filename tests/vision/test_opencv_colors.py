"""ticket-03: 全 6 色检测 + 阈值配置化。"""

from __future__ import annotations

import json

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")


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


# 6 色 BGR 值（高饱和度）
COLORS_BGR = {
    "RED": (0, 0, 220),
    "ORANGE": (0, 130, 255),
    "YELLOW": (0, 255, 255),
    "GREEN": (0, 200, 0),
    "BLUE": (220, 100, 0),
    "PURPLE": (200, 0, 150),
}


class TestAllSixColors:
    """6 种颜色各至少一个检测用例。"""

    @pytest.mark.parametrize("color", ["RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE"])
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

        results = detector.detect(img, "RED")
        assert len(results) == 2


class TestNoiseRobustness:
    """噪声鲁棒性。"""

    def test_detect_with_gaussian_noise(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        img = make_color_block_image((0, 0, 220), noise=True)
        results = detector.detect(img, "RED")
        assert len(results) >= 1
        assert abs(results[0]["center_u"] - 320) < 5


class TestThresholdConfigFile:
    """阈值从 JSON 文件加载。"""

    def test_load_thresholds_from_json(self, tmp_path):
        from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS, ColorDetector

        # 写出默认阈值到 JSON
        cfg_path = tmp_path / "color_thresholds.json"
        serializable = {}
        for color, ranges in DEFAULT_THRESHOLDS.items():
            serializable[color] = [{k: list(v) for k, v in r.items()} for r in ranges]
        cfg_path.write_text(json.dumps(serializable), encoding="utf-8")

        # 从文件加载
        loaded = ColorDetector.load_thresholds(str(cfg_path))
        detector = ColorDetector(thresholds=loaded)

        img = make_color_block_image((0, 0, 220))
        results = detector.detect(img, "RED")
        assert len(results) == 1

    def test_missing_file_uses_defaults(self):
        from embodied_agent.vision.opencv.detector import ColorDetector

        loaded = ColorDetector.load_thresholds("/nonexistent/path.json")
        assert loaded is None  # 返回 None 表示使用默认
