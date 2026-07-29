"""HSV 颜色块检测管线。对 6 种颜色使用完全相同的逻辑，仅阈值不同。"""

from __future__ import annotations

import cv2
import numpy as np

# 默认 HSV 阈值（H: 0-179, S/V: 0-255）。红色跨越 H=0/179 边界，用两组。
DEFAULT_THRESHOLDS: dict[str, list[dict[str, tuple[int, int]]]] = {
    "RED": [
        {"H": (0, 10), "S": (100, 255), "V": (100, 255)},
        {"H": (170, 179), "S": (100, 255), "V": (100, 255)},
    ],
    "ORANGE": [{"H": (11, 25), "S": (100, 255), "V": (100, 255)}],
    "YELLOW": [{"H": (26, 40), "S": (100, 255), "V": (100, 255)}],
    "GREEN": [{"H": (41, 90), "S": (80, 255), "V": (80, 255)}],
    "BLUE": [{"H": (91, 130), "S": (100, 255), "V": (100, 255)}],
    "PURPLE": [{"H": (131, 169), "S": (80, 255), "V": (80, 255)}],
}

_MIN_AREA_PX = 100
_MAX_AREA_RATIO = 0.5


class ColorDetector:
    """颜色块检测器。detect(image, color) → 候选列表。"""

    def __init__(self, thresholds: dict | None = None):
        self._thresholds = thresholds or DEFAULT_THRESHOLDS

    def colors(self) -> list[str]:
        """该检测器支持的颜色名列表（标定页全色扫描用）。"""
        return list(self._thresholds.keys())

    @staticmethod
    def load_thresholds(path: str) -> dict | None:
        """从 JSON 文件加载阈值。文件不存在或格式错误时返回 None（使用默认）。"""
        import json
        from pathlib import Path

        p = Path(path)
        if not p.exists():
            return None
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            result = {}
            for color, ranges in raw.items():
                result[color.upper()] = [{k: tuple(v) for k, v in r.items()} for r in ranges]
            return result
        except (json.JSONDecodeError, KeyError, TypeError):
            return None

    def detect(self, image: np.ndarray, color: str, profile: dict | None = None) -> list[dict]:
        """检测指定颜色的目标。

        profile: 颜色标定档案（{"ranges": 多段HSV范围, "area": (下限, 上限)}），
            由 ColorProfileStore.profile_for 编译；None 时用默认阈值与默认面积规则
            （行为与历史版本完全一致）。
        返回 [{"center_u", "center_v", "angle_deg", "area", "corners_px"}, ...]
        """
        color_upper = color.upper()
        if profile is not None:
            ranges = profile["ranges"]
            area_window = profile["area"]
        else:
            ranges = self._thresholds.get(color_upper)
            area_window = None
        if ranges is None:
            return []

        image = cv2.GaussianBlur(image, (5, 5), 0)
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        mask = self._build_mask(hsv, ranges)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        img_area = image.shape[0] * image.shape[1]
        results = []
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area_window is not None:
                if area < area_window[0] or area > area_window[1]:
                    continue
            elif area < _MIN_AREA_PX or area > img_area * _MAX_AREA_RATIO:
                continue
            rect = cv2.minAreaRect(cnt)
            (cx, cy), (w, h), angle = rect
            corners = cv2.boxPoints(rect).tolist()
            results.append(
                {
                    "center_u": float(cx),
                    "center_v": float(cy),
                    "angle_deg": float(angle),
                    "area": float(area),
                    "corners_px": [(float(p[0]), float(p[1])) for p in corners],
                }
            )

        results.sort(key=lambda r: r["area"], reverse=True)
        return results

    def _build_mask(self, hsv: np.ndarray, ranges: list[dict]) -> np.ndarray:
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for r in ranges:
            lower = np.array([r["H"][0], r["S"][0], r["V"][0]])
            upper = np.array([r["H"][1], r["S"][1], r["V"][1]])
            mask |= cv2.inRange(hsv, lower, upper)
        return mask
