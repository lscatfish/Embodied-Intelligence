# SPDX-License-Identifier: Apache-2.0
"""HSV 颜色块检测管线。对所有颜色使用完全相同的逻辑，仅阈值不同。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, TypeVar

import cv2
import numpy as np

from embodied_agent.vision.opencv.lighting import BOOSTED_CLOSE_KERNEL, boost_saturation_if_washed

# 逐色检测并发路数上限（2026-09-24 实机实测：4 路 0.73s / 6 路 0.67s / 8 路 0.72s，机器 32
# 逻辑核、cv2 内部线程 32——超过 6 路收益反转）。逐色管线不写任何共享状态（detector 里唯一
# 的 self.X 赋值在 __init__），同一份预处理结果在池内只读共享。
_DETECT_MAX_WORKERS = 6

_ColorResultT = TypeVar("_ColorResultT")


def run_colors_concurrently(colors: list[str], run: Callable[[str], _ColorResultT]) -> dict[str, _ColorResultT]:
    """逐色检测的并发扇出（全仓唯一实现）：色与色之间无数据依赖，共享只读预处理结果。

    cv2 各算子释放 GIL，故「同一张图逐色跑」在线程池里是真并行（2026-09-24 实测多色
    扫描 6 色 1.30s → 0.67s，且结果与串行逐位一致）；单色不建池（无收益）。返回顺序
    与输入一致，键为传入原名。
    """
    workers = min(len(colors), _DETECT_MAX_WORKERS)
    if workers <= 1:
        return {color: run(color) for color in colors}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(zip(colors, pool.map(run, colors)))


# 默认 HSV 阈值（H: 0-179, S/V: 0-255）。红色跨越 H=0/179 边界，用两组。
# 橙/黄边界定在 24/25：gamma 洗白相机的黄色物块实测 H=25（issue #141），
# 旧边界 25/26 会把黄块漏进橙色、黄色自身永远漏检。
# 九色域以仿真渲染色源（simulator/web/static/scene/entities.js COLOR_RGB，
# 用户 2026-09-18 实测色卡标准）为锚：仿真帧逐色实测 HSV（九块 bj1-3 源区帧
# + 托盘六槽帧）+ 真机 pack4 照片（洗白增强后橙 V≈196~201、绿 H≈55~57、
# 紫 V≈116~136）双向定稿，每色落各自域中段、互相不串色——锁色测试见
# 渲染契约 tests/simulator/render/contract.py 锁六色检出。要点：
# - GREEN/PURPLE 的 V 下限 60：色卡标准绿/紫 RGB（(0,128,0)/(128,0,128)）标称
#   V=128，渲染压亮后实测 V≈132~151；
# - 新三色靠 V 与相邻六色区分（色相同族不可分），V 域互斥不相交：BROWN
#   V(90,165) 排除亮橙（橙实测 V≈196~245），ORANGE V 下限抬到 180 反向排除
#   暗棕（实测 V≈143）；PURPLE V(60,165) / PINK V(180,255) 互斥（紫实测
#   V≈116~151、粉 V≈247，色卡标准把粉紫从旧值同为 V255 的不可分改为 V 可分）；
#   GREEN H 上限 90→85 排除青（青实测 H≈89；真机洗白绿托盘实测 H 到 81，
#   上限不能低于 85——界定在实测绿上沿与青之间）。
# 残留色相重叠（同由 find_candidates 六色先入去重归六色消化）：GREEN(41,85)
# 与 CYAN(70,110) 色相段 70~85 重叠——实测绿 H≈55~81、青 H≈89，重叠段仅亮绿
# （S≥140）会双命中；RED H(0,10) 与 BROWN H(10,20) 在闭区间端点 H=10（S≥150、
# V∈[100,165]）同样双命中——实测红 H≈0~5、棕 H≈13 均远离端点。本表不宣称现场标定——现场以观察位颜色档案采样为准；新增三色允许
# 人工矩形框采样，不依赖默认阈值先找到。
DEFAULT_THRESHOLDS: dict[str, list[dict[str, tuple[int, int]]]] = {
    # 2026-09-27 按当日实机档案（source∪target 并集）反推重标下限/色相窗；上限保持
    # 宽松以兼容仿真渲染亮端（rig 合成色 V 200~255）——旧表为上一成像时代手调值，
    # 当日九色实测全部存在窗外表（绿 V 低至 28、蓝 V 低至 66、橙 V 低至 147 被 180
    # 下限整段拒收等）。任务六色（红橙黄绿蓝紫）两两 H 互斥已验证；青/蓝、紫/粉为
    # 相邻色按色相切分（107/108 与 166/167），不再依赖 V 互斥（#1864 的 V 上限语义
    # 仅紫保留 165——粉亮端 V255 由此排除，实机紫 ≤98 与合成紫 128 均在窗内）；
    # 棕不上场，与红橙靠 V 分界（棕 ≤125 < 橙下限 135）。本表仍是兜底域——现场以
    # 观察位颜色档案采样为准，档案在时默认不参与主路（#1891 回退与九色扫描才用）。
    "RED": [
        {"H": (0, 9), "S": (132, 255), "V": (76, 255)},
        {"H": (170, 179), "S": (132, 255), "V": (76, 255)},
    ],
    "ORANGE": [{"H": (10, 19), "S": (128, 255), "V": (135, 255)}],
    "YELLOW": [{"H": (20, 33), "S": (105, 255), "V": (150, 255)}],
    "GREEN": [{"H": (52, 80), "S": (34, 255), "V": (16, 255)}],
    "BLUE": [{"H": (108, 124), "S": (92, 255), "V": (54, 255)}],
    # 紫 H 上限 2026-09-28 收 166→149：与粉窗（151~169）原重叠 17°——9/28 凌晨
    # 实测事故带（粉块 H161 命中毒紫窗+默认紫窗被当紫搬走）。实机紫 H 135~148，
    # 上限 149 留 1° 余量；149~151 为紫粉死区（宁可诚实漏检不串色）
    "PURPLE": [{"H": (131, 149), "S": (43, 255), "V": (22, 165)}],
    # CYAN 下限 87（当日实机样本 ≥90 + 渲染青 H=89 一格：finals rig 青块无档案、
    # 全靠本表，a2953d21 首版 90 恰漏渲染一格致 f1 青块全站位漏检——87 对绿侧留
    # 81~86 空环，实机绿 ≤80 / 渲染绿 52~60 均不侵入）
    "CYAN": [{"H": (87, 107), "S": (25, 255), "V": (125, 255)}],
    # 粉 H 下限 2026-09-28 回修 167→150：a2953d21 重标把下限抬过头——9/27 上午
    # 实机粉 H 实测 154~168（两站位采样窗 [154,166]/[156,168]），167 只剩 2° 重叠
    # 形同整段拒收；仿真渲染粉 H≈150 也被推出窗外串进紫窗。150 与紫数据上限
    # （H 148）保留 2° 间隙
    # 粉 H 窗 2026-09-28 定格 (151,169)：下限避紫（上限 149）、上限避红回绕段
    # （170~179）——三色零重叠。实机粉 H 154~168 全覆盖、仿真渲染粉 158~166 在窗内
    "PINK": [{"H": (151, 169), "S": (34, 255), "V": (70, 255)}],
    "BROWN": [{"H": (10, 21), "S": (50, 255), "V": (30, 125)}],
}

_MIN_AREA_PX = 100
_MAX_AREA_RATIO = 0.5
# S/V 通道上限（H 上限为 179，见 DEFAULT_THRESHOLDS）
_V_MAX = 255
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
# 位置先验检测的 aspect 下限（#1890 棕块案例）：顶面 + 同宽侧面（或贴邻块面）被洗亮
# 连成一体时 blob 实测 aspect 0.858——0.80 收下单侧粘连、仍拒双块长条（≈0.5）。
_PRIOR_ASPECT_FLOOR = 0.80
# 泛白档 S 下限（issue #1890/#1891）：腕灯直射叠放顶面/反光会让整块 S 崩到 6~13、
# V 偏暗（实测青块 S=148 < 放宽档下限 156、紫块 S=6），35 的放宽下限接不住。
# Hue 边界与 V 互斥上限原样保留——低饱和像素的 H 由噪声主导，本档只救
# 「Hue 仍在窗内、仅 S 崩塌」的块；Hue 已漂出窗（#1890 实测同块 H 跨全色轮）
# 任何 H 窗都救不了，归位置先验类方案。
_WASHED_FALLBACK_MIN_S = 5


class ColorDetector:
    """颜色块检测器。detect(image, color) → 候选列表。"""

    def __init__(self, thresholds: dict | None = None):
        self._thresholds = thresholds or DEFAULT_THRESHOLDS

    def colors(self) -> list[str]:
        """该检测器支持的颜色名列表（标定页全色扫描用）。"""
        return list(self._thresholds.keys())

    def default_ranges(self, color: str) -> list[dict] | None:
        """该色的默认阈值段（未知色 None）——检出端跨色仲裁的回退域（#1871）。"""
        return self._thresholds.get(color.upper())

    def detect(self, image: np.ndarray, color: str, profile: dict | None = None) -> list[dict]:
        """检测指定颜色的目标。

        profile: 颜色标定档案（ColorProfileStore 编译产物），形态为
            {"matchers": [{"ranges": [...], "area": (下限,上限)}, ...]}：
            逐匹配器建掩码，检出必须命中该匹配器的范围与自己的面积窗口。
            缺 matchers 键或类型不符时抛 ValueError。None 时用默认阈值与默认面积规则。
        所有模式最终都必须通过实心正方形约束。
        默认阈值路径（profile=None）先做低饱和自适应增强（gamma 洗白场景，issue #141）；
        档案路径始终用原图——档案的 S 值域与采样时一致，不可增强。
        返回 [{"center_u", "center_v", "angle_deg", "area", "corners_px"}, ...]
        """
        color_upper = color.upper()
        hsv, image_shape, close_kernel = self._preprocess(image, allow_boost=profile is None)
        return self._detect_pipeline(hsv, image_shape, color_upper, profile, close_kernel)

    def detect_prior(
        self, image: np.ndarray, color: str, profile: dict | None, *, aspect_floor: float = _PRIOR_ASPECT_FLOOR
    ) -> list[dict]:
        """位置先验检测（#1890 棕块案例）：严格档范围 + 面积窗不变，方形门失败时
        「剥须取真角点」重试——斜视透视把方形块拍成梯形（实测上窄下宽 320→400px），
        且细须（≤4px 亮线）会把 minAreaRect 撑坏（400×453）；剥须后真实四角即块的
        物理角点（现场实证解算回 30.1~30.9mm 正方形）。

        只供已知期望位的受控回退调用（backend 位置先验段）：调用方必须再做
        expected±radius 位置门与**世界系方形门**（真角点解算四边 ∈ 块边长 ±15%
        且世界 aspect ≥0.90）——那才是本方法的真正判据，aspect_floor 0.80 只是
        把长条（两块粘连 ≈0.5）挡在解算外的入围粗筛。
        """
        if profile is None:
            raise ValueError("位置先验检测必须提供颜色档案（profile）")
        hsv, image_shape, _ = self._preprocess(image, allow_boost=False)
        matchers = profile.get("matchers")
        if not isinstance(matchers, list):
            raise ValueError(f"颜色档案 matchers 形态无效: {profile!r}")
        results: list[dict] = []
        for m in matchers:
            mask = self._build_mask(hsv, m["ranges"])
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
            mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if not (m["area"][0] <= area <= m["area"][1]):
                    continue
                detection = self._rect_detection(cnt, area)
                if detection is None:
                    continue
                if self._is_square(detection, _BLOCK_MIN_ASPECT_RATIO):
                    results.append(detection)
                    continue
                if not self._is_square(detection, aspect_floor):
                    continue  # 长条拒（真角点也救不了）
                true_corner = self._true_corner_detection(cnt, m["area"])
                if true_corner is not None:
                    results.append(true_corner)
        # 多匹配器命中同一块 → 去重（与 _detect_matchers 同规则）
        merged: list[dict] = []
        for det in results:
            if all(
                (det["center_u"] - k["center_u"]) ** 2 + (det["center_v"] - k["center_v"]) ** 2 > _MATCHER_DEDUPE_PX**2
                for k in merged
            ):
                merged.append(det)
        return self.drop_contained(merged)

    @staticmethod
    def _rect_detection(cnt, area: float) -> dict | None:
        """轮廓 → minAreaRect 检出 dict（与 _detect_with 同构）。"""
        rect = cv2.minAreaRect(cnt)
        (cx, cy), (w, h), angle = rect
        if w <= 0 or h <= 0:
            return None
        return {
            "center_u": float(cx),
            "center_v": float(cy),
            "angle_deg": float(angle),
            "area": float(area),
            "corners_px": [(float(p[0]), float(p[1])) for p in cv2.boxPoints(rect)],
        }

    _WHISKER_STRIP_KERNEL = 11
    _QUAD_EPS_FRACTIONS = (0.01, 0.02, 0.03, 0.05)

    def _true_corner_detection(self, cnt, area_window: tuple[float, float]) -> dict | None:
        """剥须取真角点（#1890 棕块实证）：填充域开运算剥掉 ≤kernel/2 细须 →
        递增 epsilon 的 approxPolyDP 取 4 主角点（透视梯形的物理角点）。
        核心面积须仍在窗内；取不到 4 点返回 None。"""
        x_min, y_min = int(cnt[:, :, 0].min()), int(cnt[:, :, 1].min())
        x_max, y_max = int(cnt[:, :, 0].max()), int(cnt[:, :, 1].max())
        region = np.zeros((y_max - y_min + 3, x_max - x_min + 3), np.uint8)
        cv2.drawContours(region, [cnt - np.array([[[x_min, y_min]]], dtype=np.int32)], -1, 255, -1)
        stripped = cv2.morphologyEx(
            region, cv2.MORPH_OPEN, np.ones((self._WHISKER_STRIP_KERNEL, self._WHISKER_STRIP_KERNEL), np.uint8)
        )
        contours, _ = cv2.findContours(stripped, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        core = max(contours, key=cv2.contourArea)
        core_area = cv2.contourArea(core)
        if not (area_window[0] <= core_area <= area_window[1]):
            return None
        peri = cv2.arcLength(core, True)
        quad = None
        for eps in self._QUAD_EPS_FRACTIONS:
            approx = cv2.approxPolyDP(core, eps * peri, True).reshape(-1, 2).astype(float)
            if len(approx) == 4:
                quad = approx
                break
        if quad is None:
            return None
        quad = quad + np.array([x_min, y_min], dtype=float)
        center = quad.mean(axis=0)
        quad = np.array(sorted(quad, key=lambda p: np.arctan2(p[1] - center[1], p[0] - center[0])))
        rect = cv2.minAreaRect(quad.astype(np.float32))
        return {
            "center_u": float(center[0]),
            "center_v": float(center[1]),
            "angle_deg": float(rect[2]),
            "area": float(core_area),
            "corners_px": [(float(p[0]), float(p[1])) for p in quad],
        }

    def detect_all(
        self,
        image: np.ndarray,
        colors: list[str],
        profiles: dict[str, dict | None] | None = None,
    ) -> dict[str, list[dict]]:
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
        # 每种预处理形态先算齐（至多两份：档案路径 / 默认阈值路径），再逐色并发扇出——
        # 池内只读共享同一份 hsv，不做惰性写入（并发下惰性填充会重复计算/竞争）
        prepared: dict[bool, tuple[np.ndarray, tuple[int, ...], int | None]] = {
            allow_boost: self._preprocess(image, allow_boost=allow_boost)
            for allow_boost in {profiles_norm.get(color.upper()) is None for color in colors}
        }

        def run(color: str) -> list[dict]:
            profile = profiles_norm.get(color.upper())
            hsv, image_shape, close_kernel = prepared[profile is None]
            return self._detect_pipeline(hsv, image_shape, color.upper(), profile, close_kernel)

        return run_colors_concurrently(colors, run)

    @staticmethod
    def _preprocess(image: np.ndarray, *, allow_boost: bool) -> tuple[np.ndarray, tuple[int, ...], int | None]:
        """与颜色无关的预处理：可选洗白增强 + 高斯模糊 + HSV 转换。

        allow_boost: 默认阈值路径（profile=None）允许低饱和自适应增强；
            档案路径传 False，不做 S 增强。返回 (hsv, 图像形状, 闭运算核覆盖)。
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
    ) -> list[dict]:
        """单色后续管线：在预处理好的 HSV 上跑与 detect 完全相同的检测逻辑。"""
        if profile is None:
            ranges = self._thresholds.get(color_upper)
            if ranges is None:
                return []
            detections = self._detect_with(hsv, image_shape, ranges, area_window=None, close_kernel=close_kernel)
            return [det for det in detections if self.is_square_block(det)]

        matchers = profile.get("matchers")
        # 空 matchers 列表属合法（逐匹配器自然无结果）；仅缺失键或类型不符显式报错。
        if not isinstance(matchers, list):
            raise ValueError(
                f'颜色档案必须为 {{"matchers": [{{"ranges": [...], "area": (下限,上限)}}, ...]}} 形态，收到: {profile!r}'
            )
        strict = self._detect_matchers(hsv, image_shape, matchers)
        shape_valid = [det for det in strict if self.is_square_block(det)]

        # 先保留面积窗、仅放宽对光照敏感的 S/V，用于补回同一画面中曝光不同的完整色块。
        relaxed_matchers = [{"ranges": self._relax_sv(m["ranges"], color_upper), "area": m["area"]} for m in matchers]
        relaxed = self._detect_matchers(
            hsv,
            image_shape,
            relaxed_matchers,
            require_block_shape=True,
        )
        for det in relaxed:
            if all(
                (det["center_u"] - known["center_u"]) ** 2 + (det["center_v"] - known["center_v"]) ** 2
                >= _MATCHER_DEDUPE_PX**2
                for known in shape_valid
            ):
                shape_valid.append(det)
        # 泛白补强档（issue #1890/#1891/#1918）：与放宽档**并联取并集**（原三级全空才
        # 启用——严格/放宽档可能只命中干净槽色块就提前返回，洗白块永远轮不到本档，
        # #1918 绿块精拍漏检正死于这个顺序）。只为捞回「Hue 仍在窗内、饱和度被光照
        # 洗掉」的块；防线 = Hue 档案边界 + V 互斥上限（沿用放宽档语义）+ 定向孔洞
        # 填充（中心反光空洞只向内填、V 越互斥上限的洞不填，ADR 0031）+ 实心性门
        # （填不上的 V 互斥空环仍在此拦截）+ 方形约束 + 面积窗。
        washed_matchers = [
            {
                "ranges": [dict(r, S=(_WASHED_FALLBACK_MIN_S, r["S"][1])) for r in m["ranges"]],
                "area": m["area"],
            }
            for m in relaxed_matchers
        ]
        washed = self._detect_matchers(
            hsv,
            image_shape,
            washed_matchers,
            require_block_shape=True,
            solid_only=True,
            eligibility_ranges=[m["ranges"] for m in relaxed_matchers],
        )
        for det in washed:
            if all(
                (det["center_u"] - known["center_u"]) ** 2 + (det["center_v"] - known["center_v"]) ** 2
                >= _MATCHER_DEDUPE_PX**2
                for known in shape_valid
            ):
                shape_valid.append(det)
        if shape_valid:
            return self.drop_contained(shape_valid)

        # 档案来自另一分辨率时，旧像素面积窗可能只留下半块甚至完全漏检。
        # 仅在以上各级均无合格方形候选时取消面积窗；Hue 仍不放宽，避免相邻颜色串色。
        scale_matchers = [{"ranges": m["ranges"], "area": None} for m in relaxed_matchers]
        scale_fallback = self._detect_matchers(
            hsv,
            image_shape,
            scale_matchers,
            require_block_shape=True,
        )
        return self.drop_contained(scale_fallback)

    def _detect_matchers(
        self,
        hsv: np.ndarray,
        image_shape: tuple[int, ...],
        matchers: list[dict],
        *,
        require_block_shape: bool = False,
        solid_only: bool = False,
        eligibility_ranges: list[list[dict]] | None = None,
    ) -> list[dict]:
        """逐匹配器检测并按中心去重；预处理结果在一次 detect 内复用。

        eligibility_ranges: 与 matchers 一一对应的定向孔洞填充资格域（泛白补强档
        专用，ADR 0031）；None 不填洞。
        """
        merged: list[dict] = []
        for index, m in enumerate(matchers):
            for det in self._detect_with(
                hsv,
                image_shape,
                m["ranges"],
                area_window=m["area"],
                require_block_shape=require_block_shape,
                solid_only=solid_only,
                eligibility_ranges=eligibility_ranges[index] if eligibility_ranges is not None else None,
            ):
                # 多匹配器命中同一块 → 去重（中心距 < _MATCHER_DEDUPE_PX）
                if all(
                    (det["center_u"] - k["center_u"]) ** 2 + (det["center_v"] - k["center_v"]) ** 2
                    > _MATCHER_DEDUPE_PX**2
                    for k in merged
                ):
                    merged.append(det)
        return merged

    def _relax_sv(self, ranges: list[dict], color_upper: str) -> list[dict]:
        """保留 Hue 档案边界与承载色间分界的 V 上限，只放宽对光照敏感的 S 与 V 下限。

        V 上限对多数色只是亮度（默认表上限 255），放开好补回同块过曝半边；但紫/粉、
        橙/棕在默认表里靠 V 互斥（PURPLE/BROWN 上限 165 对 PINK/ORANGE 下限 180），
        这两色放宽档必须守住 V 上限，否则紫档案会把粉块（H≈154/S≈201/**V≈244**，
        严格档已被 S 下限挡掉）当紫块检出（issue #1864 残留放大器）。守的是**该样本
        自己**的 V 上限而非默认表 165：现场洗白紫样本 V 上限实测到 235/255，按表值
        一刀切会漏掉真紫托盘。
        """
        keep_ceiling = self._v_ceiling_is_binding(color_upper)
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
                        item["V"][1] if keep_ceiling else _V_MAX,
                    ),
                }
            )
        return relaxed

    def _v_ceiling_is_binding(self, color_upper: str) -> bool:
        """该色默认表的 V 上限是否承载色间分界（上限 < 255 即承载，放宽档需守住档案上限）。"""
        ceilings = [seg["V"][1] for seg in (self._thresholds.get(color_upper) or [])]
        return bool(ceilings) and max(ceilings) < _V_MAX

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
        self,
        hsv: np.ndarray,
        image_shape: tuple[int, ...],
        ranges: list[dict],
        area_window: tuple[float, float] | None,
        *,
        require_block_shape: bool = False,
        close_kernel: int | None = None,
        solid_only: bool = False,
        eligibility_ranges: list[dict] | None = None,
    ) -> list[dict]:
        """单组范围 + 单个面积窗口的检测管线；HSV 由 detect 预处理一次后传入。

        close_kernel: 闭运算核大小覆盖（洗白增强场景掩码碎裂需更大核），None 用默认。
        solid_only: 实心性门（泛白档专用）——RETR_CCOMP 取带层级轮廓，含内部洞的
        空心轮廓直接拒绝。亮块被 V 互斥上限剥掉内部后残留的模糊边缘空环
        （外轮廓面积≈整块、方形约束全过）只有这道门拦得住。
        eligibility_ranges: 定向孔洞填充资格域（ADR 0031 泛白补强档），None 不填洞。
        """
        mask = self._build_mask(hsv, ranges)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        close_size = close_kernel if close_kernel is not None else (7 if require_block_shape else 5)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((close_size, close_size), np.uint8))
        if eligibility_ranges is not None:
            mask = self._fill_specular_holes(mask, hsv, eligibility_ranges)

        if solid_only:
            contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
            contours = [
                cnt
                for index, cnt in enumerate(contours)
                if hierarchy[0][index][3] == -1  # 只取外层轮廓（洞自身的轮廓不带洞，须排除）
                and hierarchy[0][index][2] == -1  # 无子洞 = 实心
            ]
        else:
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
            corners = cv2.boxPoints(rect).tolist()
            detection = {
                "center_u": float(cx),
                "center_v": float(cy),
                "angle_deg": float(angle),
                "area": float(area),
                "corners_px": [(float(p[0]), float(p[1])) for p in corners],
            }
            if require_block_shape and not self.is_square_block(detection):
                continue
            results.append(detection)

        results.sort(key=lambda r: r["area"], reverse=True)
        return results

    @staticmethod
    def _fill_specular_holes(mask: np.ndarray, hsv: np.ndarray, ranges: list[dict]) -> np.ndarray:
        """定向孔洞填充（ADR 0031，issue #1918 中心反光空洞）。

        同轴/环形光照下块在光心正下方时顶面中心被镜面反射洗成低 S 白洞，掩码成
        空心环——只填「被色域完整包围的内部孔洞」（边界 flood-fill 到不了的区域），
        掩码边界一像素不动（区别于闭运算：不外扩、不圆角化、不与相邻色块粘连）。

        孔洞区域按像素资格投票决定是否整体填回：像素须 V 落在该色窗内（**守 V 互斥
        上限**——亮粉 V≈230 越紫上限 165 的洞不填，#1890 防线不因填洞失效），且
        H 在窗内或 S 低于该段 S 下限（洗白/高光像素；饱和异色侵入物两样都不沾，
        不会被并入）。区域资格票 ≥60% 才整体填回。

        统计按连通域一次算完（2026-09-24 性能修复）：原实现逐域做「全图 labels==i
        布尔比较 + 布尔索引 + mean」三步，代价随**孔洞个数**线性增长且每步都是全图
        6.3M 像素操作——蓝色掩码实测 3341 个孔洞 ⇒ 单色管线 9.95s（同一帧其他色
        69~370ms），全板多色扫描据此被拖到 11s。改为 connectedComponentsWithStats
        取每域面积 + 一次 np.bincount 统计每域合格票，再一次性 where 回写，同一语义
        下 O(像素) 与孔洞数无关。
        """
        height, width = mask.shape
        padded = cv2.copyMakeBorder(mask, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=0)
        flood = padded.copy()
        cv2.floodFill(flood, None, (0, 0), 255)
        holes = cv2.bitwise_not(flood)[1:-1, 1:-1]
        if not holes.any():
            return mask
        h_ch, s_ch, v_ch = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        eligible = np.zeros((height, width), dtype=bool)
        for seg in ranges:
            h_ok = (h_ch >= seg["H"][0]) & (h_ch <= seg["H"][1])
            v_ok = (v_ch >= seg["V"][0]) & (v_ch <= seg["V"][1])
            s_washed = s_ch <= seg["S"][0]
            eligible |= v_ok & (h_ok | s_washed)
        filled = mask.copy()
        count, labels, stats, _centroids = cv2.connectedComponentsWithStats(holes, connectivity=8)
        if count <= 1:
            return filled
        areas = stats[:, cv2.CC_STAT_AREA]
        votes = np.bincount(labels.ravel(), weights=eligible.ravel(), minlength=count)
        keep = votes / np.maximum(areas, 1) >= 0.6
        keep[0] = False  # 标签 0 = 孔洞之外的背景，不参与填充
        if keep.any():
            filled[keep[labels]] = 255
        return filled

    @staticmethod
    def is_square_block(detection: dict) -> bool:
        """按最小外接矩形强制实心正方形，排除长方形、地面碎片、警示牌和半块掩码。"""
        return ColorDetector._is_square(detection, _BLOCK_MIN_ASPECT_RATIO)

    @staticmethod
    def _is_square(detection: dict, aspect_floor: float | None) -> bool:
        """方形门单点（aspect 下限可覆盖——位置先验检测专用，None 用全局 0.90）。"""
        corners = np.array(detection["corners_px"], dtype=np.float32)
        side_a = float(np.linalg.norm(corners[1] - corners[0]))
        side_b = float(np.linalg.norm(corners[2] - corners[1]))
        if side_a <= 0 or side_b <= 0:
            return False
        rectangularity = detection["area"] / (side_a * side_b)
        aspect_ratio = min(side_a, side_b) / max(side_a, side_b)
        floor = _BLOCK_MIN_ASPECT_RATIO if aspect_floor is None else aspect_floor
        return rectangularity >= _BLOCK_MIN_RECTANGULARITY and aspect_ratio >= floor

    def _build_mask(self, hsv: np.ndarray, ranges: list[dict]) -> np.ndarray:
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for r in ranges:
            lower = np.array([r["H"][0], r["S"][0], r["V"][0]])
            upper = np.array([r["H"][1], r["S"][1], r["V"][1]])
            mask |= cv2.inRange(hsv, lower, upper)
        return mask
