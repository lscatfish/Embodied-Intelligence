"""视觉误差分析核心（issue #255，issue #257 起落 tools/vision_error/）：纯计算，零 I/O 零硬件依赖。

自一致性统计：物块全程不动，其世界坐标真值为定值，因此同色 N 个采样点
世界坐标的散差即视觉链路（检测 + Homography + 位移补偿）的误差。
每色世界坐标均值 = 该色全部有效样本的算术平均（无绝对真值概念）；
偏差 = 每样本到该色均值的距离（mm）。

环带分组：按样本像素坐标离画面中心的归一化距离（半对角线为 1）分
内/中/外三环，回答"边缘是否更差"。

掉色语义：逐色独立结算；某帧某色未检出记缺失事件，不报错；同色有效
样本数 < min_samples 时该色统计标警示。某色自第 N 站起持续缺失时给出
可检出边界信息。

本模块是测量工具的唯一新建测试缝（spec Testing Decisions）：构造样本
直接喂入，断言统计与报告文本。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import mean, stdev

DEFAULT_RING_BOUNDS: tuple[float, float] = (1.0 / 3.0, 2.0 / 3.0)
DEFAULT_MIN_SAMPLES = 5

RING_NAMES = ("内环", "中环", "外环")


@dataclass(frozen=True)
class ErrorSample:
    """一个有效测量样本：某站位某颜色的像素/世界坐标（世界坐标单位 mm）。"""

    color: str
    station_index: int
    station_label: str
    pixel_u: float
    pixel_v: float
    world_x_mm: float
    world_y_mm: float
    world_z_m: float = 0.0  # 目标面接触高度（#590 逐检测估高；0 兼容旧会话）


@dataclass(frozen=True)
class MissingEvent:
    """掉色事件：某站位某颜色未检出（不报错，只记录）。

    expected_u/expected_v：该色的预期像素位置（由该色已有样本的世界均值
    反投影回当前站位像素系）；该色此前无任何样本时不可得，为 None。
    """

    color: str
    station_index: int
    station_label: str
    expected_u: float | None = None
    expected_v: float | None = None


@dataclass(frozen=True)
class AnalyzedSample:
    """样本 + 其分析结果（偏差/环带随样本成对存放，不依赖对象身份键）。"""

    sample: ErrorSample
    deviation_mm: float
    ring: str


@dataclass(frozen=True)
class RingStats:
    """单环带的偏差统计（count=0 时统计量为 None）。"""

    name: str
    count: int
    mean_dev_mm: float | None
    max_dev_mm: float | None
    std_dev_mm: float | None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "count": self.count,
            "mean_dev_mm": self.mean_dev_mm,
            "max_dev_mm": self.max_dev_mm,
            "std_dev_mm": self.std_dev_mm,
        }


@dataclass(frozen=True)
class ColorAnalysis:
    """单颜色的自一致性统计结果。"""

    color: str
    sample_count: int
    mean_x_mm: float | None
    mean_y_mm: float | None
    mean_dev_mm: float | None
    max_dev_mm: float | None
    std_dev_mm: float | None
    rings: tuple[RingStats, ...]
    detected_stations: tuple[int, ...]
    missing_stations: tuple[int, ...]
    persistent_missing_from: int | None  # 自该站位起持续缺失（之后无任何检出）；None=无持续缺失
    warnings: tuple[str, ...] = field(default=())

    def to_dict(self) -> dict:
        return {
            "color": self.color,
            "sample_count": self.sample_count,
            "mean_x_mm": self.mean_x_mm,
            "mean_y_mm": self.mean_y_mm,
            "mean_dev_mm": self.mean_dev_mm,
            "max_dev_mm": self.max_dev_mm,
            "std_dev_mm": self.std_dev_mm,
            "rings": [ring.to_dict() for ring in self.rings],
            "detected_stations": list(self.detected_stations),
            "missing_stations": list(self.missing_stations),
            "persistent_missing_from": self.persistent_missing_from,
            "warnings": list(self.warnings),
        }


class ErrorAnalysisReport:
    """一次测量会话的分析报告：按色/按环带散差统计 + 警示 + 可检出边界。"""

    def __init__(
        self,
        *,
        colors: list[ColorAnalysis],
        samples: list[AnalyzedSample],
        missing: list[MissingEvent],
        image_width: int,
        image_height: int,
        ring_bounds: tuple[float, float],
        min_samples: int,
    ):
        self._colors = colors
        self._samples = samples
        self._missing = missing
        self.image_width = image_width
        self.image_height = image_height
        self.ring_bounds = ring_bounds
        self.min_samples = min_samples

    @property
    def colors(self) -> tuple[ColorAnalysis, ...]:
        return tuple(self._colors)

    def color(self, name: str) -> ColorAnalysis:
        found = next((c for c in self._colors if c.color == name), None)
        if found is None:
            raise KeyError(f"报告中没有颜色 {name!r}")
        return found

    @property
    def warnings(self) -> list[str]:
        return [f"{c.color}: {w}" for c in self._colors for w in c.warnings]

    def to_dict(self) -> dict:
        return {
            "image_width": self.image_width,
            "image_height": self.image_height,
            "ring_bounds": list(self.ring_bounds),
            "min_samples": self.min_samples,
            "colors": [c.to_dict() for c in self._colors],
            "warnings": self.warnings,
        }

    @staticmethod
    def _fmt(value: float | None, digits: int = 3) -> str:
        return "-" if value is None else f"{value:.{digits}f}"

    def render_text(self) -> str:
        """渲染中文统计报告文本（落盘 report.txt / 终端展示共用）。"""
        b1, b2 = self.ring_bounds
        lines = [
            "视觉误差自一致性测量报告",
            "=" * 40,
            f"图像尺寸: {self.image_width}x{self.image_height} | "
            f"环带划分（归一化半径）: 内环 <{b1:.3f}，中环 {b1:.3f}~{b2:.3f}，外环 ≥{b2:.3f}",
            f"样本总数: {len(self._samples)} | 颜色数: {len(self._colors)} | 样本不足警示线: {self.min_samples}",
            "",
        ]
        for color in self._colors:
            lines.append(f"颜色 {color.color}: 有效样本 {color.sample_count}")
            if color.sample_count:
                lines.append(f"  世界坐标均值: ({self._fmt(color.mean_x_mm, 2)}, {self._fmt(color.mean_y_mm, 2)}) mm")
                lines.append(
                    f"  偏差: 均值 {self._fmt(color.mean_dev_mm)}mm / "
                    f"最大 {self._fmt(color.max_dev_mm)}mm / 标准差 {self._fmt(color.std_dev_mm)}mm"
                )
                for ring in color.rings:
                    lines.append(
                        f"  {ring.name}: n={ring.count} 均值 {self._fmt(ring.mean_dev_mm)}mm / "
                        f"最大 {self._fmt(ring.max_dev_mm)}mm / 标准差 {self._fmt(ring.std_dev_mm)}mm"
                    )
            if color.missing_stations:
                lines.append(f"  缺失站位: {list(color.missing_stations)}")
                expected_lines = [
                    f"    {m.station_label}: 预期像素=({m.expected_u:.1f},{m.expected_v:.1f})"
                    for m in self._missing
                    if m.color == color.color and m.expected_u is not None and m.expected_v is not None
                ]
                if expected_lines:
                    lines.append("  缺失明细（预期像素位置由该色世界均值反投影）:")
                    lines.extend(expected_lines)
            if color.persistent_missing_from is not None:
                last = color.detected_stations[-1] if color.detected_stations else None
                lines.append(f"  可检出边界: 最后检出站位 {last}，自站位 {color.persistent_missing_from} 起持续缺失")
            for warning in color.warnings:
                lines.append(f"  ⚠ {warning}")
            color_samples = [a for a in self._samples if a.sample.color == color.color]
            if color_samples:
                lines.append("  逐样本明细:")
                for analyzed in color_samples:
                    sample = analyzed.sample
                    lines.append(
                        f"    {sample.station_label}: 像素=({sample.pixel_u:.1f},{sample.pixel_v:.1f}) "
                        f"世界=({sample.world_x_mm:.2f},{sample.world_y_mm:.2f})mm "
                        f"偏差={analyzed.deviation_mm:.3f}mm "
                        f"环带={analyzed.ring}"
                    )
            lines.append("")
        return "\n".join(lines)


class ErrorAnalyzer:
    """分析核心：样本集 → 按色/按环带散差统计 → 报告。纯计算，零 I/O。"""

    def __init__(
        self,
        *,
        image_width: int,
        image_height: int,
        ring_bounds: tuple[float, float] = DEFAULT_RING_BOUNDS,
        min_samples: int = DEFAULT_MIN_SAMPLES,
    ):
        if not 0 < ring_bounds[0] < ring_bounds[1]:
            raise ValueError(f"环界必须满足 0 < 内界 < 外界: {ring_bounds}")
        if min_samples < 1:
            raise ValueError(f"样本不足警示线必须 >= 1: {min_samples}")
        self._width = image_width
        self._height = image_height
        self._ring_bounds = ring_bounds
        self._min_samples = min_samples

    def ring_of(self, pixel_u: float, pixel_v: float) -> str:
        """像素点所属环带：离画面中心归一化距离（半对角线为 1）分内/中/外。"""
        radius = math.hypot(pixel_u - self._width / 2, pixel_v - self._height / 2)
        normalized = radius / (math.hypot(self._width, self._height) / 2)
        if normalized < self._ring_bounds[0]:
            return RING_NAMES[0]
        if normalized < self._ring_bounds[1]:
            return RING_NAMES[1]
        return RING_NAMES[2]

    @staticmethod
    def _deviation_stats(deviations: list[float]) -> tuple[float | None, float | None, float | None]:
        if not deviations:
            return None, None, None
        std = stdev(deviations) if len(deviations) >= 2 else 0.0
        return mean(deviations), max(deviations), std

    def analyze(self, samples: list[ErrorSample], missing: list[MissingEvent]) -> ErrorAnalysisReport:
        """自一致性统计：每色均值独立计算，按环带分组，掉色/样本不足标警示。"""
        color_order: list[str] = []
        for item in (*samples, *missing):
            if item.color not in color_order:
                color_order.append(item.color)

        analyzed: list[AnalyzedSample] = []
        colors: list[ColorAnalysis] = []
        for color in color_order:
            own = [s for s in samples if s.color == color]
            own_missing = [m for m in missing if m.color == color]
            detected = tuple(sorted(s.station_index for s in own))
            missed = tuple(sorted(m.station_index for m in own_missing))

            if own:
                mean_x = mean(s.world_x_mm for s in own)
                mean_y = mean(s.world_y_mm for s in own)
                own_analyzed = [
                    AnalyzedSample(
                        sample=s,
                        deviation_mm=math.hypot(s.world_x_mm - mean_x, s.world_y_mm - mean_y),
                        ring=self.ring_of(s.pixel_u, s.pixel_v),
                    )
                    for s in own
                ]
                analyzed.extend(own_analyzed)
                own_devs = [a.deviation_mm for a in own_analyzed]
                mean_dev, max_dev, std_dev = self._deviation_stats(own_devs)
                rings = []
                for ring_name in RING_NAMES:
                    ring_devs = [a.deviation_mm for a in own_analyzed if a.ring == ring_name]
                    r_mean, r_max, r_std = self._deviation_stats(ring_devs)
                    rings.append(
                        RingStats(
                            name=ring_name, count=len(ring_devs), mean_dev_mm=r_mean, max_dev_mm=r_max, std_dev_mm=r_std
                        )
                    )
            else:
                mean_x = mean_y = mean_dev = max_dev = std_dev = None
                rings = [
                    RingStats(name=name, count=0, mean_dev_mm=None, max_dev_mm=None, std_dev_mm=None)
                    for name in RING_NAMES
                ]

            warnings: list[str] = []
            if len(own) < self._min_samples:
                warnings.append(f"有效样本数 {len(own)} < {self._min_samples}，散差统计意义不足")

            persistent_from: int | None = None
            if missed and (not detected or max(missed) > max(detected)):
                last_detected = max(detected) if detected else -1
                persistent_from = min(m for m in missed if m > last_detected)

            colors.append(
                ColorAnalysis(
                    color=color,
                    sample_count=len(own),
                    mean_x_mm=mean_x,
                    mean_y_mm=mean_y,
                    mean_dev_mm=mean_dev,
                    max_dev_mm=max_dev,
                    std_dev_mm=std_dev,
                    rings=tuple(rings),
                    detected_stations=detected,
                    missing_stations=missed,
                    persistent_missing_from=persistent_from,
                    warnings=tuple(warnings),
                )
            )

        return ErrorAnalysisReport(
            colors=colors,
            samples=analyzed,
            missing=list(missing),
            image_width=self._width,
            image_height=self._height,
            ring_bounds=self._ring_bounds,
            min_samples=self._min_samples,
        )


__all__ = [
    "DEFAULT_MIN_SAMPLES",
    "DEFAULT_RING_BOUNDS",
    "RING_NAMES",
    "AnalyzedSample",
    "ColorAnalysis",
    "ErrorAnalysisReport",
    "ErrorAnalyzer",
    "ErrorSample",
    "MissingEvent",
    "RingStats",
]
