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
# 多匹配器检出同一块的去重中心距（px）
_MATCHER_DEDUPE_PX = 80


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

        profile: 颜色标定档案，两种形态：
            - {"matchers": [{"ranges", "area": (下限,上限)}, ...]}（ColorProfileStore 编译产物）：
              逐匹配器建掩码，检出必须命中该匹配器的范围与自己的面积窗口；
            - {"ranges", "area": (下限,上限)}：旧形态，视为单个匹配器。
            None 时用默认阈值与默认面积规则（行为与历史版本完全一致）。
        返回 [{"center_u", "center_v", "angle_deg", "area", "corners_px"}, ...]
        """
        color_upper = color.upper()
        if profile is None:
            ranges = self._thresholds.get(color_upper)
            if ranges is None:
                return []
            return self._detect_with(image, ranges, area_window=None)

        matchers = profile.get("matchers") or [profile]  # 旧形态 {"ranges","area"} → 单匹配器
        merged: list[dict] = []
        for m in matchers:
            for det in self._detect_with(image, m["ranges"], area_window=m["area"]):
                # 多匹配器命中同一块 → 去重（中心距 < _MATCHER_DEDUPE_PX）
                if all(
                    (det["center_u"] - k["center_u"]) ** 2 + (det["center_v"] - k["center_v"]) ** 2
                    > _MATCHER_DEDUPE_PX**2
                    for k in merged
                ):
                    merged.append(det)
        return self.drop_contained(merged)

    @staticmethod
    def drop_contained(detections: list[dict]) -> list[dict]:
        """包含合并：丢弃"中心落在更大检出框内且面积不足其 60%"的嵌套碎片。

        同一托盘光照不均时，不同样本的匹配器可能分别命中整盘与盘中一条——
        中心距去重接不住（条带中心偏离整盘中心 >80px），按包含关系兜底。
        空间分开的同色块（物块+托盘）不受影响。
        """
        ordered = sorted(detections, key=lambda d: d["area"], reverse=True)
        kept: list[dict] = []
        for det in ordered:
            if any(ColorDetector._contained_in(det, big) for big in kept):
                continue
            kept.append(det)
        return kept

    @staticmethod
    def _contained_in(small: dict, big: dict) -> bool:
        if small["area"] > big["area"] * 0.6:
            return False
        quad = np.array(big["corners_px"], dtype=np.float32)
        return cv2.pointPolygonTest(quad, (small["center_u"], small["center_v"]), False) >= 0

    def _detect_with(
        self, image: np.ndarray, ranges: list[dict], area_window: tuple[float, float] | None
    ) -> list[dict]:
        """单组范围 + 单个面积窗口的检测管线。area_window=None 时用默认全局面积规则。"""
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
