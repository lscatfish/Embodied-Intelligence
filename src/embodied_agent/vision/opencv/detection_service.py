# SPDX-License-Identifier: Apache-2.0
"""DetectionService：色块检测的统一入口。

工作检测、颜色标定找候选、九点标定采集三个流程共用同一套检测管线
（预处理 → 掩码 → 轮廓 → 实心正方形约束 → 矩形框），仅搜索策略不同。
策略为显式入参：调用方必须声明用哪条，杜绝"忘了注入颜色档案"的
静默退化（issue #94：九点标定曾绕开档案裸用默认阈值）。

服务本身纯计算 + 磁盘档案，不依赖 Agent 生命周期，组合根在启动时创建
单例并注入 OpenCV 后端与 GUI 路由；颜色档案存储随之全局单例。
"""

from __future__ import annotations

from enum import Enum
from statistics import median

import numpy as np

from embodied_agent.logging_utils import get_logger
from embodied_agent.vision.opencv.color_arbitration import (
    arbitrate,
    blurred_hsv,
    group_coincident_claims,
    median_hsv_in_polygon,
)
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detector import ColorDetector, run_colors_concurrently
from robot_protocol.block_specs import block_edge_m
from robot_protocol.colors import TRAY_COLORS_EN, to_en

_logger = get_logger("vision")


class SearchPolicy(Enum):
    """色块搜索策略。

    - PROFILE_THEN_DEFAULT：实例优先、默认兜底——有档案先用档案，档案零命中时
      再用默认阈值重试（2026-09-28 用户裁决对齐标定页语义；工作检测、九点标定用）
    - UNION：档案∪默认阈值并集，档案命中优先去重（召回优先；颜色标定
      找候选用——重做标定时旧档案可能已失效，单靠旧范围会漏掉要重采的块）
    - DEFAULT_ONLY：仅默认阈值
    """

    PROFILE_THEN_DEFAULT = "profile_then_default"
    UNION = "union"
    DEFAULT_ONLY = "default_only"


# find_candidates：同块去重的中心距（px）
_DEDUPE_DIST_PX = 80
# 碎片过滤下限 = 画面面积 × 比例（1_2 警示牌 1028px² / 6.3MP ≈ 0.016%）。
# 故意不用"最大候选面积×比例"：坏样本罩住桌面时巨型误检会把下限撑过真块（红托盘被误杀事件）
_FRAGMENT_IMG_RATIO = 0.0005
# 面积带：按块顶面边长分组，组内自定中位，中位 ±25% 之外的视为局部或异常框。
# 必须分组（#1926 实测）：30mm 六色与 28mm 三色（青/粉/棕）的像素面积口径本就
# 不同——28mm 块顶面平整、掩码填充率 0.82~0.98，30mm 色含印刷色格与洗白档、
# 填充率只有 0.54~0.66；混在一个总体里取中位会被 30mm 组定义，把三个 28mm 色
# 系统性顶到 1.25~1.30× 带外（现场「青/粉采不出来」的直接原因）。分组后同组
# 边长相同，直接按像素面积取中位即可。
# 带宽不能收紧：块高无法测量，第二层块距相机更近（30mm 抬升约 +13~16% 面积），
# 带宽是「同组不同层」的唯一容差来源。
_UNIFORM_AREA_MIN_FACTOR = 0.75
_UNIFORM_AREA_MAX_FACTOR = 1.25
_UNIFORM_AREA_MIN_COUNT = 3  # 组内成员数下限；不足即不过滤（中位不稳定）


def _area_class_mm(color: str) -> int:
    """块顶面边长分组键（mm）：30mm 六色一组、28mm 青/粉/棕一组。"""
    return round(block_edge_m(color) * 1000)


class DetectionService:
    """色块检测服务。detect / find_candidates 为全部公共入口。"""

    def __init__(self, detector: ColorDetector | None = None, color_profiles: ColorProfileStore | None = None):
        self._detector = detector or ColorDetector()
        self._color_profiles = color_profiles or ColorProfileStore()

    @property
    def detector(self) -> ColorDetector:
        return self._detector

    @property
    def color_profiles(self) -> ColorProfileStore:
        """颜色档案存储（标定页写盘与检测读取共用同一实例，缓存天然一致）。"""
        return self._color_profiles

    def detect(
        self,
        image: np.ndarray,
        color: str,
        waypoint: str | None = None,
        *,
        policy: SearchPolicy = SearchPolicy.PROFILE_THEN_DEFAULT,
    ) -> tuple[list[dict], str]:
        """检测指定颜色色块，返回 (检出列表, 档案状态)。

        档案状态："calibrated" = 用了该观察位的颜色档案；"default" = 无档案回退默认阈值。
        waypoint 为 None 时无档案可查，等价默认阈值。
        """
        color_en = to_en(color)
        profile = None
        if policy is not SearchPolicy.DEFAULT_ONLY and waypoint:
            profile = self._color_profiles.profile_for(waypoint, color_en)
        if policy is SearchPolicy.UNION:
            detections = self._detect_union(image, color_en, profile)
        elif profile is not None:
            detections = self._detector.detect(image, color_en, profile=profile)
            if not detections:
                self._warn_if_profile_suspect_stale(image, color_en, waypoint)
                # 实例优先、默认兜底（2026-09-28 用户裁决：生产与标定页同语义——
                # 档案覆盖缺口/失效时不再整段空检，默认表兜底后交由下游先验/
                # 唯一性/世界方形门把关；#1891 复检救援同思路）
                detections = self._detector.detect(image, color_en)
        else:
            detections = self._detector.detect(image, color_en)
        return detections, ("calibrated" if profile is not None else "default")

    def detect_prior(
        self,
        image: np.ndarray,
        color: str,
        waypoint: str,
        *,
        aspect_floor: float = 0.80,
    ) -> tuple[list[dict], str]:
        """位置先验检测（#1890 棕块案例）：档案严格范围 + 面积窗，aspect 下限放宽。

        只供受控回退链调用——调用方必须再做位置门与世界尺寸门。返回 (检出, 档案状态)。
        """
        color_en = to_en(color)
        profile = self._color_profiles.profile_for(waypoint, color_en)
        if profile is None:
            return [], "default"
        detections = self._detector.detect_prior(image, color_en, profile, aspect_floor=aspect_floor)
        return detections, "calibrated"

    def detect_multi(
        self,
        image: np.ndarray,
        colors: list[str],
        waypoint: str | None = None,
        *,
        policy: SearchPolicy = SearchPolicy.PROFILE_THEN_DEFAULT,
    ) -> dict[str, tuple[list[dict], str]]:
        """一次预处理检测多种颜色（issue #1028：detect_all 生产接线），返回 {颜色: (检出列表, 档案状态)}。

        与逐色 detect() 逐位等价（ColorDetector.detect_all 保证，等价性由
        test_detect_all_equivalence.py 深比较锁定）：与颜色无关的预处理
        （洗白增强 + GaussianBlur + BGR2HSV）每种形态只算一次，同形态多色共享，
        不再逐色重复解码/预处理。唯一有意不等价处：跨色同块认领仲裁（#1871，
        `_arbitrate_coincident`）——同块被多色认领时按档案距离赢者通吃，取代
        #1864 已废除的入库端默认域拦截。策略语义逐色保持——
        PROFILE_THEN_DEFAULT 下有档案色走档案（空检出补
        _warn_if_profile_suspect_stale 旁路告警后默认表兜底，与 detect 一致）、
        无档案色走默认阈值；DEFAULT_ONLY 全走默认阈值。UNION 是 find_candidates 专用的
        并集逻辑，不接入多色入口。
        """
        if policy is SearchPolicy.UNION:
            raise ValueError("detect_multi 不支持 UNION 策略（颜色标定 find_candidates 专用，请逐色 detect）")
        colors_en = [to_en(c) for c in colors]
        profiles: dict[str, dict | None] = {}
        for color_en in colors_en:
            profile = None
            if policy is not SearchPolicy.DEFAULT_ONLY and waypoint:
                profile = self._color_profiles.profile_for(waypoint, color_en)
            profiles[color_en] = profile
        detections = self._detector.detect_all(image, colors_en, profiles)
        # 跨色同块仲裁（#1871）：入库改用户断言制后，串色防护在检出汇聚点以
        # 档案距离赢者通吃——同块被多色认领时只保留最近色的认领
        self._arbitrate_coincident(image, colors_en, detections, profiles)
        results: dict[str, tuple[list[dict], str]] = {}
        for color, color_en in zip(colors, colors_en, strict=True):
            profile = profiles[color_en]
            color_dets = detections[color_en]
            if profile is not None and not color_dets:
                self._warn_if_profile_suspect_stale(image, color_en, waypoint)
                # 实例优先、默认兜底（与 detect 同语义，2026-09-28 裁决）
                color_dets = self._detector.detect(image, color_en)
            results[color] = (color_dets, "calibrated" if profile is not None else "default")
        return results

    def _arbitrate_coincident(
        self,
        image: np.ndarray,
        colors_en: list[str],
        detections: dict[str, list[dict]],
        profiles: dict[str, dict | None],
    ) -> None:
        """跨色同块认领仲裁（#1871）：轮廓交叠判同块（`group_coincident_claims`），
        被 ≥2 色认领的块按中位 HSV 到各认领色域（档案优先、默认阈值回退）的距离
        裁输家——就地把输家的该条检出移出其色列表。

        单色认领、相邻分立块（交叠趋近 0）零行为——与逐色 detect() 逐位等价的
        既有语义只在"同块多色认领"处有意收紧（这正是 #1864 抓错块的面）。
        """
        if len(colors_en) < 2:
            return
        claims = [(color, det) for color in colors_en for det in detections[color]]
        contested = [group for group in group_coincident_claims(claims) if len({color for color, _ in group}) > 1]
        if not contested:
            return
        hsv_img = blurred_hsv(image)
        for group in contested:
            colors_in_group = sorted({color for color, _ in group})
            domains = {color: self._arbitration_domains(color, profiles) for color in colors_in_group}
            median = median_hsv_in_polygon(hsv_img, group[0][1]["corners_px"])
            winner = arbitrate(
                median,
                colors_in_group,
                domains,
                profiled={c for c in colors_in_group if profiles.get(c) is not None},
            )
            for color, det in group:
                if color != winner:
                    detections[color].remove(det)

    def _arbitration_domains(self, color_en: str, profiles: dict[str, dict | None]) -> list[dict]:
        """认领色的 HSV 域：档案（拍平 matchers）优先，无档案回退默认阈值段。"""
        profile = profiles.get(color_en)
        if profile is not None:
            return [r for matcher in profile["matchers"] for r in matcher["ranges"]]
        return self._detector.default_ranges(color_en)

    def _warn_if_profile_suspect_stale(self, image: np.ndarray, color_en: str, waypoint: str) -> None:
        """档案疑似过期告警（issue #193）：档案路径检出为空时做默认阈值旁路试检，
        旁路能检出即告警"请重新标定"。只告警不回退——守住 PROFILE_THEN_DEFAULT
        有档案锁死的精度语义（Hue 不放宽防串色，issue #182）；旁路仅空检出路径
        触发，正常路径零开销。
        """
        if self._detector.detect(image, color_en):
            _logger.log(
                "color_profile_suspect_stale",
                f"观察位 {waypoint} 的 {color_en} 颜色档案疑似过期：档案检出为空但默认阈值可检出，请重新标定",
                level="warning",
            )

    def _detect_union(self, image: np.ndarray, color_en: str, profile: dict | None) -> list[dict]:
        """档案∪默认并集：档案命中排前，中心距 < _DEDUPE_DIST_PX 视为同一块去重。"""
        raw: list[dict] = []
        if profile is not None:
            raw.extend(self._detector.detect(image, color_en, profile=profile))
        raw.extend(self._detector.detect(image, color_en))
        kept: list[dict] = []
        for det in raw:
            if all(
                (det["center_u"] - k["center_u"]) ** 2 + (det["center_v"] - k["center_v"]) ** 2 > _DEDUPE_DIST_PX**2
                for k in kept
            ):
                kept.append(det)
        return kept

    def find_candidates(self, image: np.ndarray, waypoint: str | None = None) -> list[dict]:
        """颜色标定页用：全 9 色扫描汇总候选色块，标注猜测色。

        候选来源取并集：该观察位有颜色档案时档案检测（框准、色对）+ 默认阈值检测
        （召回兜底——重做标定的场景正是旧档案已失效，单靠旧范围会把要重采的块漏掉）；
        同一色块两路都检出时按中心距去重，档案命中优先。

        跨色同块认领走检出汇聚点的最近域仲裁（#1871 `_arbitrate_coincident`，与
        工检 `detect_multi` 同一实现）：猜测色由「块中位 HSV 到各认领色域的归一化
        距离」决定，不再由扫描序先到先得。实测（#1926）棕块被 ORANGE/RED/BROWN
        三份档案同时命中，先到先得下标签随该帧哪份档案刚好出轮廓在橙/红/棕之间
        跳变；最近域判定下棕块稳定归棕、橙块稳定归橙。

        面积带按块顶面边长分组过滤（#1926）：见 `_UNIFORM_AREA_*` 常量注释——
        30mm 与 28mm 像素面积口径不同，混在一个总体里取中位会把 28mm 三色系统性
        顶出带外。
        """
        # #1812：六色（托盘色）优先于青/粉/棕——默认粗检下新色与相邻六色同族
        # （青↔绿、粉↔紫、棕↔红），同像素可能被两色命中；六色先入同色去重集，
        # 使同色去重的「档案命中优先」在同一色内稳定，跨色归属交由下方仲裁。
        tray_en = set(TRAY_COLORS_EN)
        scan_order = sorted(self._detector.colors(), key=lambda c: (c not in tray_en, c))
        profiles = {
            color: (self._color_profiles.profile_for(waypoint, color) if waypoint else None) for color in scan_order
        }
        detections: dict[str, list[dict]] = run_colors_concurrently(
            list(scan_order), lambda color: self._detect_union(image, color, profiles[color])
        )

        # 跨色同块认领仲裁：同块被多色认领时按域距离赢者通吃（就地把输家移出）
        self._arbitrate_coincident(image, scan_order, detections, profiles)

        # 同色嵌套碎片合并（整盘 + 盘中一条的场景），跨色保留（红块压黄托盘是两个目标）
        contained_free = []
        for color, dets in detections.items():
            kept_ids = {id(d) for d in ColorDetector.drop_contained(dets)}
            contained_free.extend((color, d) for d in dets if id(d) in kept_ids)

        if not contained_free:
            return []
        floor = image.shape[0] * image.shape[1] * _FRAGMENT_IMG_RATIO
        area_candidates = [(color, det) for color, det in contained_free if det["area"] >= floor]

        # 面积带按块顶面边长分组过滤（见 _UNIFORM_AREA_* 注释）：组内成员不足即整组放行
        by_class: dict[int, list[tuple[str, dict]]] = {}
        for color, det in area_candidates:
            by_class.setdefault(_area_class_mm(color), []).append((color, det))
        filtered: list[tuple[str, dict]] = []
        for group in by_class.values():
            if len(group) < _UNIFORM_AREA_MIN_COUNT:
                filtered.extend(group)
                continue
            reference = median(det["area"] for _, det in group)
            filtered.extend(
                (color, det)
                for color, det in group
                if reference * _UNIFORM_AREA_MIN_FACTOR <= det["area"] <= reference * _UNIFORM_AREA_MAX_FACTOR
            )

        candidates = []
        for color, det in filtered:
            candidates.append(
                {
                    "index": len(candidates),
                    "guessed_color": color,
                    "center_u": det["center_u"],
                    "center_v": det["center_v"],
                    "area": det["area"],
                    "corners_px": det["corners_px"],
                }
            )
        return candidates
