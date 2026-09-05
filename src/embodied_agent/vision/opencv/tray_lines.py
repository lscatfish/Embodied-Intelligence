# SPDX-License-Identifier: Apache-2.0
"""托盘黑框线检测（issue #1333 方案 §5 + grilling 3/7 决议 3）。

每个槽周围有多层同心黑色方框（任务书写明每条线间隔 1mm），方块放入后可能
遮挡部分内侧线条。本模块在颜色候选邻域内拟合同心框，输出槽中心像素、槽
方向、line_quality 与线证据——按 #1333 黑框线评估纪律，这些只是**辅助
证据**（槽中心定位/方向估计/整板位姿/构型匹配的结构证据），调用方不得据
其单独判定槽位占用，也不得单独阻断或放行动作。

线证据语义分层（三词表 = 模块级常量 ``OCCLUSION_EVIDENCE_VOCABULARY`` 单点
定义，`SlotLineCandidate.occlusion_evidence` 产出恒在其内）：
- ``closed``：完整闭合框线（多层同心框齐备）；
- ``partial_line``：存在悬空边——某边部分缺失/配对不完整（整边擦除或
  单侧残线），只降质量不否决槽候选；
- ``line_gap``：无悬空边但边覆盖不足（层间断线缺口），同上只降质量不否决。
- 这些词只描述**线本身**的可信度；「被方块遮挡」（block_occluded）的语义
  只能由评估层结合方块候选/固连关系产生——检测层禁用该词，黑框存在不能
  单独判定槽空、缺失不能单独判定不是槽。

模块边界：
- 纯像素域：不依赖相机模型与 I/O（构造零依赖，可 L0 测试）；像素间距换算
  毫米的验证由上层消费 spacing_px 完成，不在本模块；
- 不做刚体拟合（整板位姿归上层 assessment，复用 estimate_board_transform）；
- 所有常量是管线参数，未经实体数据校准（#1333 黑框线评估纪律），生产闸值
  待 #1351 实测；`__init__(**overrides)` 提供参数注入缝（白名单为显式
  `OVERRIDABLE_PARAMS` 常量，见类前定义），测试注入参数不改变默认构造行为。

管线（方案 §5 顺序）：颜色候选外扩邻域 ROI → 灰度 → 局部自适应阈值（黑线
为前景）→ 挖除色块印刷区 → 轻度形态学闭运算 → HoughLinesP 线段提取 →
方向聚类成两组近似正交方向 → 每组按法向偏移聚簇并最小二乘拟合平行线 →
两组层中线交点 = 槽中心 → 多层同心框拟合共同中心/方向/尺度（各层离散度进
质量）→ line_quality = 层数因子 × 闭合度因子 × 拟合一致性因子。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from embodied_agent.vision.models import ColorCandidate

# 检测层线证据三词表（#1378 语义分层单点定义，全系统唯一字面量集合）：
# closed=完整闭合框线（多层同心框齐备）；partial_line=某边部分缺失/配对不完整
# （悬空边，如整边擦除）；line_gap=无悬空边但边覆盖不足（层间断线缺口）。
# 词表只描述线本身可信度、只降质量不否决；「block_occluded」（被方块遮挡）
# 归评估层（结合方块候选/固连关系），检测层禁用，黑框存在不能单独判定槽空、
# 缺失不能单独判定不是槽。词表增删只改此处，产出与 docstring 均引用本常量。
OCCLUSION_EVIDENCE_VOCABULARY: frozenset[str] = frozenset({"closed", "partial_line", "line_gap"})


@dataclass(frozen=True)
class SlotLineCandidate:
    """槽黑框线候选（辅助证据值对象，issue #1333 方案 §5）。

    occlusion_evidence 是检测层线证据三词表（词表单点定义
    ``OCCLUSION_EVIDENCE_VOCABULARY``：closed/partial_line/line_gap，语义
    见模块 docstring）：只描述线本身的可信度，只降质量不否定候选——
    块遮挡语义（block_occluded）由评估层结合方块候选/固连关系产生，检测层
    禁用；线证据只作中心/方向/板拟合质量增强与评估融合，不构成槽占用/
    槽空的单点判定。
    """

    center_px: tuple[float, float]  # 槽中心像素（全图坐标）
    angle_deg: float  # 槽方向（图像系，度，mod 90 规范——方框 90° 对称）
    line_quality: float  # [0,1] 综合质量（层数/闭合度/拟合残差派生）
    layer_count: int  # 拟合到的同心框层数
    spacing_px: tuple[float, ...]  # 相邻同心框间距证据（像素，外→内）
    occlusion_evidence: str  # 线证据三词表（"closed"/"partial_line"/"line_gap"）
    evidence: tuple[str, ...]  # 中间证据标签


@dataclass(frozen=True)
class _FitLine:
    """一组共线 Hough 线段的最小二乘拟合线（ROI 局部坐标系）。"""

    theta_deg: float  # 拟合方向角（度）
    rho_px: float  # 法向偏移（像素）：n·p = rho，n 为 theta_deg 的法向
    span_px: float  # 簇内线段沿线投影区间并集长度（闭合度覆盖分子）


def _wrap180(deg: float) -> float:
    """角差折到 (−180, 180]。"""
    return (deg + 180.0) % 360.0 - 180.0


def _line_angle_diff(a_deg: float, b_deg: float) -> float:
    """两条直线的无向方向差（度，[0, 90]）：直线无向（φ ≡ φ+180）。

    如 φ=0 与 φ=179.64 的有效差是 0.36°（同向），不是 179.64°。
    """
    raw = abs(_wrap180(a_deg - b_deg))
    return min(raw, 180.0 - raw)


def _normal(theta_deg: float) -> np.ndarray:
    """方向角对应的单位法向（图像系：x 右 y 下）。"""
    t = math.radians(theta_deg)
    return np.array([-math.sin(t), math.cos(t)])


# 显式可覆盖参数白名单，公开供测试防漂移断言（#1385-1 评审 S-6）：新增可调参数
# 须显式登记；防未来大写类常量静默扩权。须与 TrayLineDetector 的可覆盖管线常量
# 一一对应（漂移有测试锁：test_tray_lines 断言 OVERRIDABLE_PARAMS 恰等于当前类
# 大写常量集）。
OVERRIDABLE_PARAMS: frozenset[str] = frozenset(
    {
        "ROI_EXPAND_RATIO",
        "EXCLUDE_INFLATE_PX",
        "ADAPTIVE_BLOCK_SIZE",
        "ADAPTIVE_C",
        "CLOSE_KERNEL",
        "HOUGH_THRESHOLD",
        "HOUGH_MIN_LENGTH",
        "HOUGH_MAX_GAP",
        "DIR_GROUP_TOL_DEG",
        "RHO_MERGE_TOL_PX",
        "MIN_LAYER_HALF_WIDTH_PX",
        "QUALITY_LAYER_SATURATION",
        "QUALITY_CONSISTENCY_K",
        "QUALITY_ANGLE_K",
        "QUALITY_ORTHO_K",
        "MIN_EDGE_COVERAGE",
        "DEDUP_RADIUS_RATIO",
    }
)


class TrayLineDetector:
    """托盘槽黑框线检测器（纯像素域，输出仅辅助证据）。

    以下全部是管线参数：未经实体数据校准（#1333 黑框线评估纪律），生产闸值
    待 #1351 实测；此处只影响候选生成与评分形状，不构成占用判定阈值，也不
    写死黑线数量、像素间距或遮挡比例的生产语义。
    """

    ROI_EXPAND_RATIO = 2.2  # 颜色候选包围半径外扩比例（须罩住最外层同心框、避免罩进相邻槽）
    EXCLUDE_INFLATE_PX = 2.0  # 色块挖除多边形外扩像素（消色块边缘残留前景环）
    ADAPTIVE_BLOCK_SIZE = 35  # 自适应阈值窗口（奇数像素）
    ADAPTIVE_C = 12.0  # 自适应阈值偏置（低于局部均值该值判黑线前景）
    CLOSE_KERNEL = 3  # 形态学闭运算核（像素，弥合黑线细缝）
    HOUGH_THRESHOLD = 18  # HoughLinesP 投票数
    HOUGH_MIN_LENGTH = 20.0  # 最短线段（像素）
    HOUGH_MAX_GAP = 12.0  # 断线连接容差（像素；小于缺口宽度避免误连）
    DIR_GROUP_TOL_DEG = 12.0  # 线段进组方向容差（度，正交两组各 ±该值）
    RHO_MERGE_TOL_PX = 6.0  # 平行线偏移合并容差（像素，需大于黑线宽度抖动）
    MIN_LAYER_HALF_WIDTH_PX = 12.0  # 最小层半宽（防黑线双边缘误配成层）
    QUALITY_LAYER_SATURATION = 4.0  # 层数因子饱和值（评分形状参数，非生产闸）
    QUALITY_CONSISTENCY_K = 4.0  # 层中心离散衰减率（一致性因子形状参数）
    QUALITY_ANGLE_K = 0.08  # 拟合角离散衰减率（1/度，形状参数）
    QUALITY_ORTHO_K = 0.05  # 正交残差衰减率（1/度，形状参数）
    MIN_EDGE_COVERAGE = 0.75  # 边覆盖低于该值判断裂（证据描述，非占用闸）
    DEDUP_RADIUS_RATIO = 1.0  # 同框候选去重半径（× 平均层全宽）

    def __init__(self, **overrides) -> None:
        """参数注入缝：仅接受显式白名单 ``OVERRIDABLE_PARAMS`` 键的覆盖。

        - 实例属性优先于类属性（算法体内 `self.XXX` 引用直接生效）；
        - 未知键抛 TypeError（注入键名拼写错误即时暴露，不静默忽略）；
        - 默认构造（无参）行为与此前完全一致，管线参数仍未经实体校准
          （#1333 黑框线评估纪律，生产闸值待 #1351 实测）。
        """
        allowed = OVERRIDABLE_PARAMS
        unknown = set(overrides) - allowed
        if unknown:
            raise TypeError(
                f"TrayLineDetector 参数注入键不在白名单: {sorted(unknown)}（允许的管线参数键：{sorted(allowed)}）"
            )
        for key, value in overrides.items():
            setattr(self, key, value)

    def detect_tray_line_candidates(
        self, image: np.ndarray, color_candidates: Sequence[ColorCandidate]
    ) -> list[SlotLineCandidate]:
        """在颜色候选邻域内检测槽同心黑框线，输出辅助证据候选。

        image：BGR 图；color_candidates 限定 ROI 搜索域（避免全图误检），
        其色块区域同时被挖除出黑线证据。线证据不足的邻域静默跳过——
        不产出候选不构成该处无槽的结论（#1333 空帧语义）。
        """
        if not color_candidates:
            return []
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        exclude_polys = [self._exclusion_polygon(c) for c in color_candidates]
        found: list[tuple[SlotLineCandidate, float]] = []
        for cand in color_candidates:
            result = self._detect_around(gray, cand, exclude_polys)
            if result is not None:
                found.append(result)
        return self._dedup(found)

    # ---- ROI 与预处理 -------------------------------------------------

    def _exclusion_polygon(self, cand: ColorCandidate) -> np.ndarray:
        """色块挖除多边形：角点凸包按径向外扩，消色块边缘残留的前景环。"""
        pts = np.asarray(cand.corners_px, dtype=np.float64)
        if pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 3:
            raise ValueError(f"颜色候选 {cand.color} corners_px 非法：{cand.corners_px!r}")
        center = pts.mean(axis=0)
        directions = pts - center
        norms = np.maximum(np.linalg.norm(directions, axis=1), 1e-9)
        inflated = pts + directions / norms[:, None] * self.EXCLUDE_INFLATE_PX
        hull = cv2.convexHull(inflated.astype(np.float32))
        return hull.reshape(-1, 2).astype(np.float64)

    def _candidate_radius(self, cand: ColorCandidate) -> float:
        """候选包围半径（角点到中心最大距离）。"""
        pts = np.asarray(cand.corners_px, dtype=np.float64)
        return float(np.max(np.linalg.norm(pts - np.asarray(cand.center_px, dtype=np.float64), axis=1)))

    def _detect_around(
        self, gray: np.ndarray, cand: ColorCandidate, exclude_polys: list[np.ndarray]
    ) -> tuple[SlotLineCandidate, float] | None:
        """单候选邻域的完整管线；证据不足返回 None。返回值携带平均层全宽（去重用）。"""
        height, width = gray.shape
        cx, cy = cand.center_px
        radius = self._candidate_radius(cand) * self.ROI_EXPAND_RATIO
        x0 = max(0, int(math.floor(cx - radius)))
        y0 = max(0, int(math.floor(cy - radius)))
        x1 = min(width, int(math.ceil(cx + radius)) + 1)
        y1 = min(height, int(math.ceil(cy + radius)) + 1)
        if min(x1 - x0, y1 - y0) < self.ADAPTIVE_BLOCK_SIZE:
            return None

        roi = gray[y0:y1, x0:x1]
        binary = cv2.adaptiveThreshold(
            roi,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY_INV,
            self.ADAPTIVE_BLOCK_SIZE,
            self.ADAPTIVE_C,
        )
        self._exclude_candidate_regions(binary, exclude_polys, (x0, y0))
        binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, np.ones((self.CLOSE_KERNEL, self.CLOSE_KERNEL), np.uint8))

        segments = self._extract_segments(binary)
        groups = self._split_direction_groups(segments)
        if groups is None:
            return None
        _, group_a, group_b = groups
        if len(group_a) < 2 or len(group_b) < 2:
            return None
        fit_a = self._fit_parallel_lines(group_a)
        fit_b = self._fit_parallel_lines(group_b)
        if fit_a is None or fit_b is None:
            return None
        theta_a, lines_a = fit_a
        theta_b, lines_b = fit_b
        anchor_local = np.asarray(cand.center_px, dtype=np.float64) - np.array([x0, y0], dtype=np.float64)
        pairs_a, dangling_a = self._pair_layers(lines_a, float(_normal(theta_a) @ anchor_local))
        pairs_b, dangling_b = self._pair_layers(lines_b, float(_normal(theta_b) @ anchor_local))
        if not pairs_a or not pairs_b:
            return None
        layer_count = min(len(pairs_a), len(pairs_b))

        # 完整层（两组同位配对，内→外序）的层中心与平均半宽
        centers: list[np.ndarray] = []
        half_widths: list[float] = []
        for k in range(layer_count):
            a1, a2 = pairs_a[k]
            b1, b2 = pairs_b[k]
            point = self._intersect(
                _normal(theta_a), (a1.rho_px + a2.rho_px) / 2.0, _normal(theta_b), (b1.rho_px + b2.rho_px) / 2.0
            )
            if point is None:
                return None
            centers.append(point)
            half_widths.append(((a2.rho_px - a1.rho_px) + (b2.rho_px - b1.rho_px)) / 4.0)
        center = np.mean(centers, axis=0)
        widths = [2.0 * h for h in half_widths]  # 内→外递增
        spacing = tuple(widths[k + 1] - widths[k] for k in range(len(widths) - 1))

        quality, coverages, metrics = self._derive_quality(
            pairs_a, pairs_b, dangling_a, dangling_b, layer_count, centers, center, theta_a, theta_b, lines_a, lines_b
        )
        occlusion = self._occlusion_evidence(dangling_a, dangling_b, coverages)
        mean_full_width = float(np.mean(widths))
        evidence = (
            f"segments={len(segments)}",
            f"group_a={len(group_a)}/group_b={len(group_b)}",
            f"pairs_a={len(pairs_a)}/pairs_b={len(pairs_b)}",
            f"layers={layer_count}",
            f"center_rms_ratio={metrics['center_rms_ratio']:.3f}",
            f"angle_rms_deg={metrics['angle_rms_deg']:.2f}",
            f"ortho_res_deg={metrics['ortho_res_deg']:.2f}",
            f"layer_factor={metrics['layer_factor']:.3f}/closure={metrics['closure']:.3f}/consistency={metrics['consistency']:.3f}",
        )
        candidate = SlotLineCandidate(
            center_px=(float(center[0]) + x0, float(center[1]) + y0),
            angle_deg=((theta_a + 45.0) % 90.0) - 45.0,  # mod 90 规范到 [−45, 45)（方框 90° 对称）
            line_quality=quality,
            layer_count=layer_count,
            spacing_px=spacing,
            occlusion_evidence=occlusion,
            evidence=evidence,
        )
        return candidate, mean_full_width

    def _exclude_candidate_regions(
        self, binary: np.ndarray, polys: list[np.ndarray], roi_origin: tuple[int, int]
    ) -> None:
        """把色块多边形内部从黑线前景中挖除（印刷色不是黑线证据）。"""
        mask = np.zeros(binary.shape, np.uint8)
        origin = np.asarray(roi_origin, dtype=np.float64)
        for poly in polys:
            cv2.fillPoly(mask, [np.round(poly - origin).astype(np.int32)], 255)
        binary[mask > 0] = 0

    # ---- 线段提取与方向分组 -------------------------------------------

    def _extract_segments(self, binary: np.ndarray) -> np.ndarray:
        """HoughLinesP 线段提取，返回 (N,4) 端点数组（x1,y1,x2,y2）。"""
        raw = cv2.HoughLinesP(
            binary,
            1,
            np.pi / 180.0,
            self.HOUGH_THRESHOLD,
            minLineLength=self.HOUGH_MIN_LENGTH,
            maxLineGap=self.HOUGH_MAX_GAP,
        )
        if raw is None:
            return np.zeros((0, 4), np.float64)
        return raw.reshape(-1, 4).astype(np.float64)

    def _split_direction_groups(
        self, segments: np.ndarray
    ) -> tuple[float, list[tuple[np.ndarray, float, float]], list[tuple[np.ndarray, float, float]]] | None:
        """线段按方向聚成两组近似正交方向（组 A ≈ θ，组 B ≈ θ+90），离群丢弃。

        返回 (θ90 主轴, 组 A 线段, 组 B 线段)；证据不足返回 None。
        线段元素为 (端点数组, 角度度, 长度像素)。
        """
        if len(segments) < 2:
            return None
        deltas = segments[:, 2:] - segments[:, :2]
        lengths = np.hypot(deltas[:, 0], deltas[:, 1])
        angles = np.degrees(np.arctan2(deltas[:, 1], deltas[:, 0])) % 180.0
        if float(lengths.sum()) <= 0.0:
            return None
        theta90 = self._dominant_axis(angles, lengths)
        group_a: list[tuple[np.ndarray, float, float]] = []
        group_b: list[tuple[np.ndarray, float, float]] = []
        for seg, angle, length in zip(segments, angles, lengths):
            if _line_angle_diff(float(angle), theta90) <= self.DIR_GROUP_TOL_DEG:
                group_a.append((seg, float(angle), float(length)))
            elif _line_angle_diff(float(angle), theta90 + 90.0) <= self.DIR_GROUP_TOL_DEG:
                group_b.append((seg, float(angle), float(length)))
        return theta90, group_a, group_b

    def _dominant_axis(self, angles_deg: np.ndarray, weights: np.ndarray) -> float:
        """4φ 长度加权圆均值求主轴方向，折到 [0, 90)。

        方框两组正交边（θ 与 θ+90）须视为同一主轴：2φ 统计下二者方向正好
        相反、等权时互相抵消（均值角退化为噪声），故用 4φ（φ ≡ φ+90 ≡
        φ+180 ≡ φ+270 同向）——只定主轴，A/B 组归属由无向角差判据划分。
        """
        doubled = np.radians(4.0 * angles_deg)
        sx = float(np.sum(weights * np.cos(doubled)))
        sy = float(np.sum(weights * np.sin(doubled)))
        if sx == 0.0 and sy == 0.0:
            return 0.0
        return (math.degrees(math.atan2(sy, sx)) / 4.0) % 90.0

    @staticmethod
    def _mean_direction(angles_deg: np.ndarray, weights: np.ndarray) -> float:
        """2φ 长度加权圆均值求组内同族方向，折到 [0, 180)（直线无向）。

        只对同族方向（组内 ±容差）使用：2φ 下 φ ≡ φ+180 同向、无正交抵消。
        """
        doubled = np.radians(2.0 * angles_deg)
        sx = float(np.sum(weights * np.cos(doubled)))
        sy = float(np.sum(weights * np.sin(doubled)))
        if sx == 0.0 and sy == 0.0:
            return 0.0
        return (math.degrees(math.atan2(sy, sx)) / 2.0) % 180.0

    # ---- 平行线拟合与同心层配对 ---------------------------------------

    def _fit_parallel_lines(self, group: list[tuple[np.ndarray, float, float]]) -> tuple[float, list[_FitLine]] | None:
        """组内线段按法向偏移聚簇，每簇端点做正交回归（PCA）拟合成一条线。

        返回 (组精拟合方向角, 拟合线列表)；少于 2 条线段返回 None。
        """
        if len(group) < 2:
            return None
        angles = np.array([g[1] for g in group])
        lengths = np.array([g[2] for g in group])
        theta = self._mean_direction(angles, lengths)
        normal = _normal(theta)
        rhos = np.array([float(normal @ ((seg[:2] + seg[2:]) / 2.0)) for seg, _, _ in group])
        order = np.argsort(rhos)
        clusters: list[list[int]] = []
        for idx in order:
            if not clusters or rhos[idx] - rhos[clusters[-1][-1]] > self.RHO_MERGE_TOL_PX:
                clusters.append([int(idx)])
            else:
                clusters[-1].append(int(idx))
        lines: list[_FitLine] = []
        for cluster in clusters:
            segs = [group[i][0] for i in cluster]
            pts = np.concatenate([[seg[:2], seg[2:]] for seg in segs], axis=0)
            line = self._pca_line(pts, theta)
            line = _FitLine(
                theta_deg=line.theta_deg,
                rho_px=line.rho_px,
                span_px=self._merged_span(segs, line.theta_deg),
            )
            lines.append(line)
        return theta, lines

    def _pca_line(self, pts: np.ndarray, ref_theta_deg: float) -> _FitLine:
        """点集正交回归直线：PCA 主成分方向 + 均值点偏移。"""
        center = pts.mean(axis=0)
        cov = np.cov(pts.T) if len(pts) > 1 else np.zeros((2, 2))
        values, vectors = np.linalg.eigh(cov)
        direction = vectors[:, int(np.argmax(values))]
        theta = math.degrees(math.atan2(float(direction[1]), float(direction[0])))
        # 方向就近规范到参考角 ±90° 内（保持与组角同族，避免 180° 翻转；
        # floor(x+0.5) 而非 round——银行家舍入在 ±90° 边界会漏翻）
        theta += 180.0 * math.floor(_wrap180(ref_theta_deg - theta) / 180.0 + 0.5)
        return _FitLine(theta_deg=theta, rho_px=float(_normal(theta) @ center), span_px=0.0)

    @staticmethod
    def _merged_span(segs: list[np.ndarray], theta_deg: float) -> float:
        """簇内线段沿拟合方向投影区间的并集长度（像素）。

        Hough 对一条粗黑线会返回多条平行缘线，长度直接加总会高估 3~4 倍；
        覆盖度必须用区间并集（缺口表现为区间空隙）。
        """
        t = np.array([math.cos(math.radians(theta_deg)), math.sin(math.radians(theta_deg))])
        intervals = sorted((float(min(t @ seg[:2], t @ seg[2:])), float(max(t @ seg[:2], t @ seg[2:]))) for seg in segs)
        total = 0.0
        cur_lo, cur_hi = intervals[0]
        for lo, hi in intervals[1:]:
            if lo <= cur_hi:
                cur_hi = max(cur_hi, hi)
            else:
                total += cur_hi - cur_lo
                cur_lo, cur_hi = lo, hi
        return total + cur_hi - cur_lo

    def _pair_layers(
        self, lines: list[_FitLine], anchor_rho: float
    ) -> tuple[list[tuple[_FitLine, _FitLine]], list[_FitLine]]:
        """同心层锚点配对：两侧各取距锚点（颜色候选中心的法向投影）最近的线，
        由内向外逐层配对——同心框层必须包含槽中心，防止邻槽线串成伪层。

        未配进的线（单侧多余/窄对残线）作为悬空边返回——缺口不构成否决，
        进遮挡证据与质量惩罚。
        """
        inner = sorted((line for line in lines if line.rho_px <= anchor_rho), key=lambda line: -line.rho_px)
        outer = sorted((line for line in lines if line.rho_px > anchor_rho), key=lambda line: line.rho_px)
        paired: list[tuple[_FitLine, _FitLine]] = []
        used: set[int] = set()
        for line_inner, line_outer in zip(inner, outer):
            if (line_outer.rho_px - line_inner.rho_px) / 2.0 >= self.MIN_LAYER_HALF_WIDTH_PX:
                paired.append((line_inner, line_outer))
                used.update((id(line_inner), id(line_outer)))
        dangling = [line for line in lines if id(line) not in used]
        return paired, dangling

    def _intersect(self, normal_a: np.ndarray, rho_a: float, normal_b: np.ndarray, rho_b: float) -> np.ndarray | None:
        """两条中线（n·p = rho）的交点；近奇异返回 None。"""
        matrix = np.array([[normal_a[0], normal_a[1]], [normal_b[0], normal_b[1]]])
        if abs(np.linalg.det(matrix)) < 1e-9:
            return None
        return np.linalg.solve(matrix, np.array([rho_a, rho_b]))

    # ---- 质量派生与遮挡证据 -------------------------------------------

    def _derive_quality(
        self,
        pairs_a: list[tuple[_FitLine, _FitLine]],
        pairs_b: list[tuple[_FitLine, _FitLine]],
        dangling_a: list[_FitLine],
        dangling_b: list[_FitLine],
        layer_count: int,
        centers: list[np.ndarray],
        center: np.ndarray,
        theta_a: float,
        theta_b: float,
        lines_a: list[_FitLine],
        lines_b: list[_FitLine],
    ) -> tuple[float, list[float], dict[str, float]]:
        """line_quality = 层数因子 × 闭合度因子 × 拟合一致性因子（自定权重）。

        - 层数因子：min(1, 层数 / 饱和值)，饱和值只定评分形状不锁黑线数量；
        - 闭合度：配对边覆盖（簇内线段长 / 正交侧层全宽）均值，悬空边计入
          分母惩罚（缺边 = 0 覆盖）；
        - 拟合一致性：exp 衰减合成——层中心离散（相对平均半宽归一）、拟合角
          离散（度）、两组正交残差（度）。

        返回 (quality, 各配对边覆盖列表, 质量分解指标)。
        """
        layer_factor = min(1.0, layer_count / self.QUALITY_LAYER_SATURATION)

        coverages: list[float] = []
        for pairs, ortho_pairs in ((pairs_a, pairs_b), (pairs_b, pairs_a)):
            for k, (line1, line2) in enumerate(pairs):
                (o1, o2) = ortho_pairs[min(k, len(ortho_pairs) - 1)]
                ref = o2.rho_px - o1.rho_px  # 正交侧同层全宽 = 该层边的理论长度
                for line in (line1, line2):
                    coverages.append(min(1.0, line.span_px / ref) if ref > 0 else 1.0)
        n_dangling = len(dangling_a) + len(dangling_b)
        closure = sum(coverages) / (len(coverages) + n_dangling) if coverages or n_dangling else 0.0

        center_rms = float(np.sqrt(np.mean([np.sum((c - center) ** 2) for c in centers]))) if centers else 0.0
        mean_half = (
            float(np.mean([abs(line2.rho_px - line1.rho_px) / 2.0 for line1, line2 in pairs_a])) if pairs_a else 1.0
        )
        center_rms_ratio = center_rms / mean_half if mean_half > 0 else 0.0
        angle_devs = [_line_angle_diff(line.theta_deg, theta_a) for line in lines_a] + [
            _line_angle_diff(line.theta_deg, theta_b) for line in lines_b
        ]
        angle_rms = float(np.sqrt(np.mean(np.square(angle_devs)))) if angle_devs else 0.0
        ortho_res = 90.0 - _line_angle_diff(theta_b, theta_a)
        consistency = (
            math.exp(-self.QUALITY_CONSISTENCY_K * center_rms_ratio)
            * math.exp(-self.QUALITY_ANGLE_K * angle_rms)
            * math.exp(-self.QUALITY_ORTHO_K * ortho_res)
        )
        quality = float(np.clip(layer_factor * closure * consistency, 0.0, 1.0))
        metrics = {
            "layer_factor": layer_factor,
            "closure": closure,
            "consistency": consistency,
            "center_rms_ratio": center_rms_ratio,
            "angle_rms_deg": angle_rms,
            "ortho_res_deg": ortho_res,
        }
        return quality, coverages, metrics

    def _occlusion_evidence(
        self,
        dangling_a: list[_FitLine],
        dangling_b: list[_FitLine],
        coverages: list[float],
    ) -> str:
        """检测层线证据归一映射（产出恒 ∈ OCCLUSION_EVIDENCE_VOCABULARY 三词表）。

        判定逻辑不变（悬空边优先于缺口）：
        - 存在悬空边（某边部分缺失/配对不完整）→ ``partial_line``；
        - 无悬空边但边覆盖不足（层间断线缺口）→ ``line_gap``；
        - 完整闭合 → ``closed``。
        映射自旧词表（``*_edge_partial``/``*_edge_partial+segment_gap`` →
        ``partial_line``；``edge_segment_gap`` → ``line_gap``；``closed`` →
        ``closed``）。三词只描述线本身，不产生 block_occluded（归评估层，
        检测层禁用）；缺口只降质量不否决。产出回填前经词表常量校验，词表
        漂移（增删词）时立即暴露而非静默产出词表外值。
        """
        if dangling_a or dangling_b:
            result = "partial_line"
        elif any(coverage < self.MIN_EDGE_COVERAGE for coverage in coverages):
            result = "line_gap"
        else:
            result = "closed"
        if result not in OCCLUSION_EVIDENCE_VOCABULARY:
            raise RuntimeError(f"线证据产出 {result!r} 不在词表 {OCCLUSION_EVIDENCE_VOCABULARY}")
        return result

    # ---- 输出去重 -------------------------------------------------------

    def _dedup(self, found: list[tuple[SlotLineCandidate, float]]) -> list[SlotLineCandidate]:
        """同一槽的多个颜色候选邻域（如物块叠槽同色双检）各自检出同一框线时，
        按中心距（平均层全宽 × 比例）去重，保留质量最高者。"""
        kept: list[tuple[SlotLineCandidate, float]] = []
        for item in sorted(found, key=lambda pair: pair[0].line_quality, reverse=True):
            cand, mean_full_width = item
            if all(
                math.hypot(cand.center_px[0] - other.center_px[0], cand.center_px[1] - other.center_px[1])
                > self.DEDUP_RADIUS_RATIO * ref_width
                for other, ref_width in kept
            ):
                kept.append(item)
        return [cand for cand, _ in kept]


__all__ = ["OCCLUSION_EVIDENCE_VOCABULARY", "OVERRIDABLE_PARAMS", "SlotLineCandidate", "TrayLineDetector"]
