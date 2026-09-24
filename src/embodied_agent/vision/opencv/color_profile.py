# SPDX-License-Identifier: Apache-2.0
"""颜色档案：标定时采样色块 HSV 分布与面积，检测时按观察位编译为过滤档案。

存储（观察位级，与 homography 层目录平级）：
    runtime_config/calibration/colors/{waypoint}.json   {"colors": {"RED": {"samples": [...]}, ...}}

采样（sample_color_region）：轮廓或手动矩形内像素的 HSV 分位数（去头尾各 5%）
外扩固定安全边距；红色 H 跨 0/179 边界时拆双段。检测时同色多样本范围取并集、
面积取样本 min/max × [AREA_MIN_FACTOR, AREA_MAX_FACTOR]。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from embodied_agent.vision.opencv.white_point import normalize_white_point

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

COLOR_CALIB_DIR = Path("runtime_config/calibration/colors")

# 分位数裁剪：去头尾各 5% 离群像素（高光、阴影、描边噪点）
_QUANTILE_LO = 5.0
_QUANTILE_HI = 95.0
# 安全边距：覆盖"换个位置后的小幅光照波动"（H: 0-179，S/V: 0-255）。
# 数值经 testing-data FULL 图回归调定：过宽会导致暗托盘样本罩住地面杂物（误检）、
# 红/橙相邻色相互相串色；过窄则换个光照批次就漏检。
_MARGIN_H = 3
_MARGIN_S = 20
_MARGIN_V = 20
# 手动矩形剔边（px）：防手抖框到背景
_RECT_TRIM_PX = 4
# 手动矩形多数派过滤：矩形内目标应占多数，以中位数为中心剔除离群背景像素（H 环形距离）
_RECT_FILTER_DH = 15
_RECT_FILTER_DS = 60
_RECT_FILTER_DV = 60
# 面积窗口：标定面积 × [0.4, 2.5]（回归调定：0.4 下限杀掉半块大小的碎片，
# 2.5 上限容纳同观察位不同层的尺度差与轻微连片）
AREA_MIN_FACTOR = 0.4
AREA_MAX_FACTOR = 2.5

_H_MAX = 179
_SV_MAX = 255


@dataclass
class ColorSample:
    """一次采样的结果：HSV 范围（可多段）+ 轮廓面积 + 中位数（护栏/展示用）。"""

    ranges: list[dict[str, tuple[int, int]]]
    area: float
    median_hsv: tuple[int, int, int] | None = None

    def to_dict(self) -> dict:
        return {
            "ranges": [{k: list(v) for k, v in r.items()} for r in self.ranges],
            "area": self.area,
            "median_hsv": list(self.median_hsv) if self.median_hsv else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ColorSample:
        ranges = [{k: tuple(v) for k, v in r.items()} for r in data["ranges"]]
        med = data.get("median_hsv")
        return cls(ranges=ranges, area=float(data["area"]), median_hsv=tuple(med) if med else None)


def sample_color_region(
    image: np.ndarray, *, contour: np.ndarray | None = None, rect: tuple[int, int, int, int] | None = None
) -> ColorSample:
    """从轮廓或手动矩形采样色块，返回 HSV 范围 + 面积。

    contour: cv2 轮廓（Nx1x2 或 Nx2 点集），内部栅格化为掩码取像素，面积取 contourArea。
    rect: (x, y, w, h) 手动矩形，先剔除边缘 _RECT_TRIM_PX，面积取剔边后矩形面积。
    两路径统一过中位数多数派过滤（ADR 0031）：轮廓内高光离群像素（低 S 高 V 镜面斑）
    不得污染样本——原只矩形路径过滤，轮廓路径样本带毒是「标定后认不出」的根源之一
    （2026-09-24 实机黄块采 12 次仍不稳）。二选一，都不传给 ValueError。
    HSV 转换前做与检测管线一致的高斯模糊。
    """
    if cv2 is None:
        raise RuntimeError("opencv-python 未安装")
    if contour is None and rect is None:
        raise ValueError("必须提供 contour 或 rect 之一")

    blurred = cv2.GaussianBlur(normalize_white_point(image), (5, 5), 0)
    hsv = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)

    if contour is not None:
        cnt = contour.reshape(-1, 2).astype(np.int32)
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        cv2.fillPoly(mask, [cnt], 255)
        area = float(cv2.contourArea(cnt))
        pixels = hsv[mask > 0]
        pixels = _dominant_pixels(pixels)
    else:
        x, y, w, h = rect
        t = _RECT_TRIM_PX
        x0, y0 = max(0, x + t), max(0, y + t)
        x1, y1 = min(hsv.shape[1], x + w - t), min(hsv.shape[0], y + h - t)
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"矩形过小（剔边后为空）: {rect}")
        pixels = hsv[y0:y1, x0:x1].reshape(-1, 3)
        area = float((x1 - x0) * (y1 - y0))
        pixels = _dominant_pixels(pixels)

    if pixels.size == 0:
        raise ValueError("采样区域内没有像素")
    # H 环形百分位（#1914 麻点贴纸后红样本跨 0/179 双峰）：线性百分位会把双峰
    # 两侧拉满全色轮 [0,179]——红档案匹配一切（2026-09-24 P1 黄块当红块抓放实证）。
    # 先取圆均值中心，把像素折进 [-90,90) 环形域再算百分位；紧贴单簇的非跨零色
    # 与线性口径等价，跨零红得到窄双段
    angles = np.deg2rad(pixels[:, 0].astype(np.float64) * 2.0)  # H 双倍角（0-179 折环）
    center_h = float(np.rad2deg(np.arctan2(np.sin(angles).mean(), np.cos(angles).mean())) / 2.0) % 180.0
    dh = ((pixels[:, 0].astype(np.float64) - center_h + 90.0) % 180.0) - 90.0
    lo = np.percentile(pixels, _QUANTILE_LO, axis=0)
    hi = np.percentile(pixels, _QUANTILE_HI, axis=0)

    h_lo = int(center_h + np.percentile(dh, _QUANTILE_LO)) - _MARGIN_H
    h_hi = int(center_h + np.percentile(dh, _QUANTILE_HI)) + _MARGIN_H
    s_range = (max(0, int(lo[1]) - _MARGIN_S), min(_SV_MAX, int(hi[1]) + _MARGIN_S))
    v_range = (max(0, int(lo[2]) - _MARGIN_V), min(_SV_MAX, int(hi[2]) + _MARGIN_V))

    ranges: list[dict[str, tuple[int, int]]] = []
    if h_lo < 0:  # 下界跨 0 → 拆 [0, h_hi] 与 [180+h_lo, 179]
        ranges.append({"H": (0, min(_H_MAX, h_hi)), "S": s_range, "V": v_range})
        ranges.append({"H": (180 + h_lo, _H_MAX), "S": s_range, "V": v_range})
    elif h_hi > _H_MAX:  # 上界跨 179 → 拆 [h_lo, 179] 与 [0, h_hi-180]
        ranges.append({"H": (max(0, h_lo), _H_MAX), "S": s_range, "V": v_range})
        ranges.append({"H": (0, h_hi - 180), "S": s_range, "V": v_range})
    else:
        ranges.append({"H": (h_lo, h_hi), "S": s_range, "V": v_range})
    median_s = int(np.median(pixels[:, 1]))
    median_v = int(np.median(pixels[:, 2]))
    median_hsv = (int(center_h), median_s, median_v)  # H 取环形中心（跨零红不取线性中位 ~90）
    return ColorSample(ranges=ranges, area=area, median_hsv=median_hsv)


def _dominant_pixels(pixels: np.ndarray) -> np.ndarray:
    """多数派过滤：以 HSV 中位数为中心剔除离群背景像素（H 按环形距离）。

    前提：目标色块在矩形内占多数。过滤后占比不足一半时返回原像素（矩形基本框准了）。
    """
    med = np.median(pixels, axis=0)
    dh = np.abs(pixels[:, 0].astype(np.int32) - med[0])
    dh = np.minimum(dh, 180 - dh)  # H 环形
    keep = (
        (dh <= _RECT_FILTER_DH)
        & (np.abs(pixels[:, 1] - med[1]) <= _RECT_FILTER_DS)
        & (np.abs(pixels[:, 2] - med[2]) <= _RECT_FILTER_DV)
    )
    if keep.sum() < len(pixels) * 0.5:
        return pixels
    return pixels[keep]


def merge_samples(samples: list[ColorSample]) -> dict | None:
    """同色多样本编译为检测档案：{"matchers": [{"ranges", "area"}, ...]}，每样本一个匹配器。

    检出必须同时命中某一样本的 HSV 范围与该样本自己的面积窗口（×[AREA_MIN/MAX_FACTOR]）。
    远景/近景混采时面积可差几十倍，合并 min~max 的全局窗口会形同虚设，故按样本独立开窗。
    空列表返回 None。
    """
    if not samples:
        return None
    matchers = [
        {"ranges": list(s.ranges), "area": (s.area * AREA_MIN_FACTOR, s.area * AREA_MAX_FACTOR)} for s in samples
    ]
    return {"matchers": matchers}


@dataclass
class ColorProfileStore:
    """按观察位持久化颜色档案。文件缺失/格式错误一律视为无档案（回退默认阈值）。"""

    base_dir: Path | str = COLOR_CALIB_DIR
    _cache: dict[str, dict[str, list[ColorSample]]] = field(default_factory=dict)

    def _path(self, waypoint: str) -> Path:
        return Path(self.base_dir) / f"{waypoint}.json"

    def _load_waypoint(self, waypoint: str) -> dict[str, list[ColorSample]]:
        if waypoint in self._cache:
            return self._cache[waypoint]
        colors: dict[str, list[ColorSample]] = {}
        path = self._path(waypoint)
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                for color, entry in raw.get("colors", {}).items():
                    colors[color.upper()] = [ColorSample.from_dict(s) for s in entry.get("samples", [])]
            except (json.JSONDecodeError, KeyError, TypeError, ValueError):
                colors = {}
        self._cache[waypoint] = colors
        return colors

    def _save_waypoint(self, waypoint: str) -> None:
        colors = self._cache.get(waypoint, {})
        data = {
            "waypoint": waypoint,
            "colors": {color: {"samples": [s.to_dict() for s in samples]} for color, samples in colors.items()},
        }
        path = self._path(waypoint)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_samples(self, waypoint: str, color: str) -> list[ColorSample]:
        return list(self._load_waypoint(waypoint).get(color.upper(), []))

    def has_profile(self, waypoint: str) -> bool:
        return any(self._load_waypoint(waypoint).values())

    def profile_for(self, waypoint: str, color: str) -> dict | None:
        """编译该观察位指定颜色的检测档案（{"matchers": [...]} 形态，每样本一个匹配器）。无样本返回 None。"""
        return merge_samples(self._load_waypoint(waypoint).get(color.upper(), []))

    def add_sample(self, waypoint: str, color: str, sample: ColorSample) -> None:
        colors = self._load_waypoint(waypoint)
        colors.setdefault(color.upper(), []).append(sample)
        self._save_waypoint(waypoint)

    def delete_sample(self, waypoint: str, color: str, index: int) -> bool:
        colors = self._load_waypoint(waypoint)
        samples = colors.get(color.upper(), [])
        if not (0 <= index < len(samples)):
            return False
        samples.pop(index)
        self._save_waypoint(waypoint)
        return True

    def reload(self, waypoint: str) -> None:
        """热更新：丢弃缓存，下次访问时从磁盘重读（标定页写盘后调用）。"""
        self._cache.pop(waypoint, None)


# ─── 现场配置项描述符（规范 §4 注册表 + 组合根，#813） ───
# calibration/colors 目录的补建/校验知识归属本模块（owner），runtime_config 只认契约。
# 校验语义自 runtime_config 搬回（#813）：逐样本 ColorSample.from_dict 校验，文案逐位保持。


def _create_colors_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def _validate_colors(root: Path) -> None:
    for path in root.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if path.parent != root or not isinstance(data, dict) or data.get("waypoint") != path.stem:
                raise ValueError
            colors = data["colors"]
            if not isinstance(colors, dict):
                raise ValueError
            for color, entry in colors.items():
                if not isinstance(color, str) or not isinstance(entry, dict) or not isinstance(entry["samples"], list):
                    raise ValueError
                for sample in entry["samples"]:
                    ColorSample.from_dict(sample)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise RuntimeConfigError(f"颜色档案格式无效: {path}") from exc


COLORS_CONFIG_ITEM = RuntimeConfigItem(
    key="calibration/colors",
    kind="dir",
    create_default=_create_colors_dir,
    validate=_validate_colors,
)
