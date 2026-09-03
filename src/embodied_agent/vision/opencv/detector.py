# SPDX-License-Identifier: Apache-2.0
"""HSV 颜色块检测管线。对 9 种颜色使用完全相同的逻辑，仅阈值不同。

检测出口为强类型 ColorCandidate（issue #1333）：颜色/像素中心/角点/面积/
方向/检测质量；不决定 block/tray_slot 归属。quality 由正方形几何门的
裕度派生（_square_quality），面积规格一致性不进本层（detector 无相机
高度信息，area_px 留给分类层）。
"""

from __future__ import annotations

import cv2
import numpy as np

from embodied_agent.vision.models import ColorCandidate
from embodied_agent.vision.opencv.lighting import BOOSTED_CLOSE_KERNEL, boost_saturation_if_washed

# 默认 HSV 阈值（H: 0-179, S/V: 0-255）。红色跨越 H=0/179 边界，用两组。
# 橙/黄边界定在 24/25：gamma 洗白相机的黄色物块实测 H=25（issue #141），
# 旧边界 25/26 会把黄块漏进橙色、黄色自身永远漏检。
DEFAULT_THRESHOLDS: dict[str, list[dict[str, tuple[int, int]]]] = {
    "RED": [
        {"H": (0, 10), "S": (100, 255), "V": (100, 255)},
        {"H": (170, 179), "S": (100, 255), "V": (100, 255)},
    ],
    "ORANGE": [{"H": (11, 24), "S": (100, 255), "V": (100, 255)}],
    "YELLOW": [{"H": (25, 40), "S": (100, 255), "V": (100, 255)}],
    "GREEN": [{"H": (41, 90), "S": (80, 255), "V": (80, 255)}],
    "BLUE": [{"H": (101, 130), "S": (100, 255), "V": (100, 255)}],
    "PURPLE": [{"H": (131, 169), "S": (80, 255), "V": (80, 255)}],
    # 总决赛新增三色（issue #1332）：初值仅保证管线可跑通，现场以颜色档案为准
    "CYAN": [{"H": (91, 100), "S": (80, 255), "V": (80, 255)}],
    "PINK": [{"H": (141, 175), "S": (40, 255), "V": (120, 255)}],
    # 棕=暗橙（低明度与亮橙区分，H 与 ORANGE 重叠靠 V 截断）
    "BROWN": [{"H": (10, 30), "S": (50, 255), "V": (20, 120)}],
}

_MIN_AREA_PX = 100
_MAX_AREA_RATIO = 0.5
# 多匹配器检出同一块的去重中心距（px）
_MATCHER_DEDUPE_PX = 80
# 颜色档案跨分辨率/光照失配时的候选兜底：Hue 保持档案约束，S/V 仅放宽到可见色块范围。
_PROFILE_FALLBACK_MIN_S = 35
_PROFILE_FALLBACK_MIN_V = 20
_PROFILE_FALLBACK_S_MARGIN = 40
_PROFILE_FALLBACK_V_MARGIN = 80
_PROFILE_FALLBACK_MIN_AREA_RATIO = 0.0005
_PROFILE_FALLBACK_MAX_AREA_RATIO = 0.12
# 色块顶面必须接近实心正方形；0.90 保留真实图片中透视最明显的完整色块（实测最低 0.907）。
_BLOCK_MIN_RECTANGULARITY = 0.75
_BLOCK_MIN_ASPECT_RATIO = 0.90


class ColorDetector:
    """颜色块检测器。detect(image, color) → ColorCandidate 候选列表。"""

    def __init__(self, thresholds: dict | None = None):
        self._thresholds = thresholds or DEFAULT_THRESHOLDS

    def colors(self) -> list[str]:
        """该检测器支持的颜色名列表（标定页全色扫描用）。"""
        return list(self._thresholds.keys())

    def detect(self, image: np.ndarray, color: str, profile: dict | None = None) -> list[ColorCandidate]:
        """检测指定颜色的目标。

        profile: 颜色标定档案（ColorProfileStore 编译产物），形态为
            {"matchers": [{"ranges": [...], "area": (下限,上限)}, ...]}：
            逐匹配器建掩码，检出必须命中该匹配器的范围与自己的面积窗口。
            缺 matchers 键或类型不符时抛 ValueError。None 时用默认阈值与默认面积规则。
        所有模式最终都必须通过实心正方形约束。
        默认阈值路径（profile=None）先做低饱和自适应增强（gamma 洗白场景，issue #141）；
        档案路径始终用原图——档案的 S 值域与采样时一致，不可增强。
        """
        color_upper = color.upper()
        hsv, image_shape, close_kernel = self._preprocess(image, allow_boost=profile is None)
        return self._detect_pipeline(hsv, image_shape, color_upper, profile, close_kernel)

    def detect_all(
        self,
        image: np.ndarray,
        colors: list[str],
        profiles: dict[str, dict | None] | None = None,
    ) -> dict[str, list[ColorCandidate]]:
        """一次预处理检测多种颜色，返回 {颜色名: 检出列表}（issue #357）。

        与逐色调用 detect() 逐位数学等价：与颜色无关的预处理（洗白增强 +
        GaussianBlur + BGR2HSV）每种形态只做一次，各色跑与 detect 完全相同
        的后续管线。预处理按"是否允许洗白增强"分两种形态——默认阈值路径
        （profile 为 None）允许增强，档案路径始终用原图；同形态的多色共享
        同一份预处理结果。

        colors: 颜色名列表（大小写不敏感），结果 dict 按传入原名做键。
        profiles: {颜色名: 编译后 profile}（键大小写不敏感），缺省或某色缺失
            时该色走默认阈值路径，与 detect(img, color, profile=None) 一致。
        """
        profiles_norm = {k.upper(): v for k, v in (profiles or {}).items()}
        # 每种预处理形态惰性各算一次（allow_boost=True/False 至多两份）
        prepared: dict[bool, tuple[np.ndarray, tuple[int, ...], int | None]] = {}
        results: dict[str, list[ColorCandidate]] = {}
        for color in colors:
            color_upper = color.upper()
            profile = profiles_norm.get(color_upper)
            allow_boost = profile is None
            if allow_boost not in prepared:
                prepared[allow_boost] = self._preprocess(image, allow_boost=allow_boost)
            hsv, image_shape, close_kernel = prepared[allow_boost]
            results[color] = self._detect_pipeline(hsv, image_shape, color_upper, profile, close_kernel)
        return results

    @staticmethod
    def _preprocess(image: np.ndarray, *, allow_boost: bool) -> tuple[np.ndarray, tuple[int, ...], int | None]:
        """与颜色无关的预处理：可选洗白增强 + 高斯模糊 + HSV 转换。

        allow_boost: 默认阈值路径（profile=None）允许低饱和自适应增强；
            档案路径传 False，始终用原图。返回 (hsv, 图像形状, 闭运算核覆盖)。
        """
        close_kernel: int | None = None
        if allow_boost:
            image, boosted = boost_saturation_if_washed(image)
            if boosted:
                close_kernel = BOOSTED_CLOSE_KERNEL
        blurred = cv2.GaussianBlur(image, (5, 5), 0)
        hsv = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)
        return hsv, image.shape, close_kernel

    def _detect_pipeline(
        self,
        hsv: np.ndarray,
        image_shape: tuple[int, ...],
        color_upper: str,
        profile: dict | None,
        close_kernel: int | None,
    ) -> list[ColorCandidate]:
        """单色后续管线：在预处理好的 HSV 上跑与 detect 完全相同的检测逻辑。"""
        if profile is None:
            ranges = self._thresholds.get(color_upper)
            if ranges is None:
                return []
            detections = self._detect_with(
                hsv, image_shape, color_upper, ranges, area_window=None, close_kernel=close_kernel
            )
            return [det for det in detections if self.is_square_block(det)]

        matchers = profile.get("matchers")
        # 空 matchers 列表属合法（逐匹配器自然无结果）；仅缺失键或类型不符显式报错。
        if not isinstance(matchers, list):
            raise ValueError(
                f'颜色档案必须为 {{"matchers": [{{"ranges": [...], "area": (下限,上限)}}, ...]}} 形态，收到: {profile!r}'
            )
        strict = self._detect_matchers(hsv, image_shape, color_upper, matchers)
        shape_valid = [det for det in strict if self.is_square_block(det)]

        # 先保留面积窗、仅放宽对光照敏感的 S/V，用于补回同一画面中曝光不同的完整色块。
        relaxed_matchers = [{"ranges": self._relax_sv(m["ranges"]), "area": m["area"]} for m in matchers]
        relaxed = self._detect_matchers(
            hsv,
            image_shape,
            color_upper,
            relaxed_matchers,
            require_block_shape=True,
        )
        for det in relaxed:
            if all(
                (det.center_px[0] - known.center_px[0]) ** 2 + (det.center_px[1] - known.center_px[1]) ** 2
                >= _MATCHER_DEDUPE_PX**2
                for known in shape_valid
            ):
                shape_valid.append(det)
        if shape_valid:
            return self.drop_contained(shape_valid)

        # 档案来自另一分辨率时，旧像素面积窗可能只留下半块甚至完全漏检。
        # 仅在前两级均无合格方形候选时取消面积窗；Hue 仍不放宽，避免相邻颜色串色。
        scale_matchers = [{"ranges": m["ranges"], "area": None} for m in relaxed_matchers]
        scale_fallback = self._detect_matchers(
            hsv,
            image_shape,
            color_upper,
            scale_matchers,
            require_block_shape=True,
        )
        return self.drop_contained(scale_fallback)

    def _detect_matchers(
        self,
        hsv: np.ndarray,
        image_shape: tuple[int, ...],
        color_upper: str,
        matchers: list[dict],
        *,
        require_block_shape: bool = False,
    ) -> list[ColorCandidate]:
        """逐匹配器检测并按中心去重；预处理结果在一次 detect 内复用。"""
        merged: list[ColorCandidate] = []
        for m in matchers:
            for det in self._detect_with(
                hsv,
                image_shape,
                color_upper,
                m["ranges"],
                area_window=m["area"],
                require_block_shape=require_block_shape,
            ):
                # 多匹配器命中同一块 → 去重（中心距 < _MATCHER_DEDUPE_PX）
                if all(
                    (det.center_px[0] - k.center_px[0]) ** 2 + (det.center_px[1] - k.center_px[1]) ** 2
                    > _MATCHER_DEDUPE_PX**2
                    for k in merged
                ):
                    merged.append(det)
        return merged

    @staticmethod
    def _relax_sv(ranges: list[dict]) -> list[dict]:
        """保留 Hue 档案边界，只放宽对光照敏感的 S/V，并取消脆弱的亮度上限。"""
        relaxed = []
        for item in ranges:
            relaxed.append(
                {
                    "H": item["H"],
                    "S": (
                        max(_PROFILE_FALLBACK_MIN_S, item["S"][0] - _PROFILE_FALLBACK_S_MARGIN),
                        255,
                    ),
                    "V": (
                        max(_PROFILE_FALLBACK_MIN_V, item["V"][0] - _PROFILE_FALLBACK_V_MARGIN),
                        255,
                    ),
                }
            )
        return relaxed

    @staticmethod
    def drop_contained(detections: list[ColorCandidate]) -> list[ColorCandidate]:
        """包含合并：丢弃"中心落在更大检出框内且面积不足其 60%"的嵌套碎片。

        同一托盘光照不均时，不同样本的匹配器可能分别命中整盘与盘中一条——
        中心距去重接不住（条带中心偏离整盘中心 >80px），按包含关系兜底。
        空间分开的同色块（物块+托盘）不受影响。
        """
        ordered = sorted(detections, key=lambda d: d.area_px, reverse=True)
        kept: list[ColorCandidate] = []
        for det in ordered:
            if any(ColorDetector._contained_in(det, big) for big in kept):
                continue
            kept.append(det)
        return kept

    @staticmethod
    def _contained_in(small: ColorCandidate, big: ColorCandidate) -> bool:
        if small.area_px > big.area_px * 0.6:
            return False
        quad = np.array(big.corners_px, dtype=np.float32)
        return cv2.pointPolygonTest(quad, small.center_px, False) >= 0

    def _detect_with(
        self,
        hsv: np.ndarray,
        image_shape: tuple[int, ...],
        color_upper: str,
        ranges: list[dict],
        area_window: tuple[float, float] | None,
        *,
        require_block_shape: bool = False,
        close_kernel: int | None = None,
    ) -> list[ColorCandidate]:
        """单组范围 + 单个面积窗口的检测管线；HSV 由 detect 预处理一次后传入。

        close_kernel: 闭运算核大小覆盖（洗白增强场景掩码碎裂需更大核），None 用默认。
        """
        mask = self._build_mask(hsv, ranges)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        close_size = close_kernel if close_kernel is not None else (7 if require_block_shape else 5)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((close_size, close_size), np.uint8))

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        img_area = image_shape[0] * image_shape[1]
        results = []
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area_window is not None:
                if area < area_window[0] or area > area_window[1]:
                    continue
            elif require_block_shape:
                if area < img_area * _PROFILE_FALLBACK_MIN_AREA_RATIO:
                    continue
                if area > img_area * _PROFILE_FALLBACK_MAX_AREA_RATIO:
                    continue
            elif area < _MIN_AREA_PX or area > img_area * _MAX_AREA_RATIO:
                continue
            rect = cv2.minAreaRect(cnt)
            (cx, cy), (w, h), angle = rect
            if w <= 0 or h <= 0:
                continue
            corners_px = tuple((float(p[0]), float(p[1])) for p in cv2.boxPoints(rect).tolist())
            area_px = float(area)
            rectangularity, aspect_ratio = self._square_metrics(corners_px, area_px)
            if require_block_shape and not self._passes_square_gate(rectangularity, aspect_ratio):
                continue
            results.append(
                ColorCandidate(
                    color=color_upper,
                    center_px=(float(cx), float(cy)),
                    corners_px=corners_px,
                    area_px=area_px,
                    angle_deg=float(angle),
                    quality=self._square_quality(rectangularity, aspect_ratio),
                )
            )

        results.sort(key=lambda r: r.area_px, reverse=True)
        return results

    @staticmethod
    def _square_metrics(corners_px: tuple[tuple[float, float], ...], area_px: float) -> tuple[float, float]:
        """最小外接矩形角点 → (矩形度, 长宽比)；退化边返回 (0, 0)（不过正方形门）。"""
        corners = np.array(corners_px, dtype=np.float32)
        side_a = float(np.linalg.norm(corners[1] - corners[0]))
        side_b = float(np.linalg.norm(corners[2] - corners[1]))
        if side_a <= 0 or side_b <= 0:
            return (0.0, 0.0)
        rectangularity = area_px / (side_a * side_b)
        aspect_ratio = min(side_a, side_b) / max(side_a, side_b)
        return rectangularity, aspect_ratio

    @staticmethod
    def _passes_square_gate(rectangularity: float, aspect_ratio: float) -> bool:
        """实心正方形门（is_square_block 与管线内门共用同一判定）。"""
        return rectangularity >= _BLOCK_MIN_RECTANGULARITY and aspect_ratio >= _BLOCK_MIN_ASPECT_RATIO

    @staticmethod
    def _square_quality(rectangularity: float, aspect_ratio: float) -> float:
        """正方形门裕度派生的检测质量 [0,1]（#1333 决议 1）。

        rect_margin = clamp((矩形度 − 下限)/(1 − 下限))、aspect_margin =
        clamp((长宽比 − 下限)/(1 − 下限))，quality = 两裕度均值。面积规格
        一致性不进本口径（detector 无相机高度信息，area_px 留给分类层）。
        """
        rect_margin = min(
            1.0, max(0.0, (rectangularity - _BLOCK_MIN_RECTANGULARITY) / (1.0 - _BLOCK_MIN_RECTANGULARITY))
        )
        aspect_margin = min(1.0, max(0.0, (aspect_ratio - _BLOCK_MIN_ASPECT_RATIO) / (1.0 - _BLOCK_MIN_ASPECT_RATIO)))
        return (rect_margin + aspect_margin) / 2.0

    @staticmethod
    def is_square_block(detection: ColorCandidate) -> bool:
        """按最小外接矩形强制实心正方形，排除长方形、地面碎片、警示牌和半块掩码。"""
        rectangularity, aspect_ratio = ColorDetector._square_metrics(detection.corners_px, detection.area_px)
        return ColorDetector._passes_square_gate(rectangularity, aspect_ratio)

    def _build_mask(self, hsv: np.ndarray, ranges: list[dict]) -> np.ndarray:
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for r in ranges:
            lower = np.array([r["H"][0], r["S"][0], r["V"][0]])
            upper = np.array([r["H"][1], r["S"][1], r["V"][1]])
            mask |= cv2.inRange(hsv, lower, upper)
        return mask
