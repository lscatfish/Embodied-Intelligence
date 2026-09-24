# SPDX-License-Identifier: Apache-2.0
"""相似色检出仲裁（issue #1871）：同一色块被多色认领时按域距离赢者通吃。

颜色入库改用户断言制（废除 #1864 的默认域入库拦截）后，串色防护从入库闸门
挪到检出汇聚点：多色检测把所有颜色的认领收拢后，描述同一物理色块（轮廓交叠
率 ≥ ``ARBITRATE_OVERLAP_RATIO``）的跨色认领，按块中位 HSV 到各认领色 HSV 域
（实测档案优先，无档案回退默认阈值）的归一化距离判给最近色——区分依据是现场
自采的档案，两色越相近，两份实样的分界越准（2026-09-19 真机实测：粉
(172,137,168) 距粉档案 0、距红域环形色相差 9 → 判粉；红 (4,190,138) 反之）。

同块判据用轮廓交叠率而非中心距：同一块的双色认领来自同一组像素的两种颜色
掩码，轮廓近乎重合（交叠≈1）；相邻分立块即使中心距很小，交叠也趋近 0——
多色表面检测中相邻不同色块（红块旁黄块）是两个目标，不得合并。

距离设计：色相按 0-179 环形取到区间最近端（红跨零由范围表自身拆双段表达），
S/V 线性取到区间最近端；三通道各自归一后相加，色相按半圈归一（同族色色相差
小、S/V 为主判别量时避免色相权重被稀释）。并列（如青绿重叠段内双方域内距离
同为 0）按「有档案者胜 → 字母序」稳定裁决——有档案意味着现场实测背书。
"""

from __future__ import annotations

import math

import cv2
import numpy as np

from embodied_agent.vision.opencv.white_point import normalize_white_point

# 同块判定：两认领多边形交叠率（交集面积 / 较小者面积）≥ 该值视为同一物理色块
ARBITRATE_OVERLAP_RATIO = 0.7
# 色相环形周长（OpenCV H: 0-179）
_H_CIRCUMFERENCE = 180
# 距离归一化分母：色相半圈、S/V 满量程
_H_NORM = 90.0
_SV_NORM = 255.0


def _hue_circ_distance(a: int, b: int) -> float:
    """两点色相环形距离（0-179 圆上）：min(|a−b|, 180−|a−b|)。"""
    d = abs(a - b)
    return float(min(d, _H_CIRCUMFERENCE - d))


def _hue_gap(value: int, lo: int, hi: int) -> float:
    """色相到闭区间 [lo, hi] 的环形距离（区间自身不跨零，跨零红由双段表达）：
    到两端点环形距离取小。"""
    if lo <= value <= hi:
        return 0.0
    return min(_hue_circ_distance(value, lo), _hue_circ_distance(value, hi))


def _channel_gap(value: int, lo: int, hi: int) -> float:
    """线性通道（S/V）到闭区间的距离，区间内为 0。"""
    if lo <= value <= hi:
        return 0.0
    return float(lo - value if value < lo else value - hi)


def hsv_domain_distance(hsv: tuple[int, int, int], ranges: list[dict]) -> float:
    """单 HSV 点到颜色域（多段 ranges）的归一化距离：落进任一段为 0，否则取最近段。"""
    best = math.inf
    for r in ranges:
        d = (
            _hue_gap(hsv[0], *r["H"]) / _H_NORM
            + _channel_gap(hsv[1], *r["S"]) / _SV_NORM
            + _channel_gap(hsv[2], *r["V"]) / _SV_NORM
        )
        best = min(best, d)
    return float(best)


def claims_same_block(det_a: dict, det_b: dict) -> bool:
    """两个检出是否描述同一物理色块：多边形交叠率（交集 / 较小者面积）≥ 阈值。

    检出四角是旋转矩形（凸），经 intersectConvexConvex 求交；无交集返回 False。
    """
    pa = np.asarray(det_a["corners_px"], dtype=np.float32).reshape(-1, 2)
    pb = np.asarray(det_b["corners_px"], dtype=np.float32).reshape(-1, 2)
    inter, _points = cv2.intersectConvexConvex(pa, pb)
    if inter <= 0.0:
        return False
    smaller = min(cv2.contourArea(pa), cv2.contourArea(pb))
    return bool(smaller > 0.0 and inter / smaller >= ARBITRATE_OVERLAP_RATIO)


def group_coincident_claims(claims: list[tuple[str, dict]]) -> list[list[tuple[str, dict]]]:
    """按同块判定做传递闭包分组（同色重复认领同样归组，交由调用方保留其一）。"""
    groups: list[list[tuple[str, dict]]] = []
    for claim in claims:
        merged: list[tuple[str, dict]] = [claim]
        remaining: list[list[tuple[str, dict]]] = []
        for group in groups:
            if any(claims_same_block(claim[1], det) for _, det in group):
                merged.extend(group)
            else:
                remaining.append(group)
        groups = [*remaining, merged]
    return groups


def blurred_hsv(image_bgr: np.ndarray) -> np.ndarray:
    """仲裁取值与采样/检测同源：参照白点归一（ADR 0031）+ 高斯模糊后转 HSV。"""
    return cv2.cvtColor(cv2.GaussianBlur(normalize_white_point(image_bgr), (5, 5), 0), cv2.COLOR_BGR2HSV)


def median_hsv_in_polygon(hsv: np.ndarray, corners_px) -> tuple[int, int, int]:
    """检出四角多边形内的中位 HSV；空区域 ValueError（该抛就抛）。"""
    cnt = np.asarray(corners_px, dtype=np.int32).reshape(-1, 2)
    mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
    cv2.fillPoly(mask, [cnt], 255)
    pixels = hsv[mask > 0]
    if pixels.size == 0:
        raise ValueError("仲裁区域没有像素")
    return tuple(int(v) for v in np.median(pixels, axis=0))


def arbitrate(
    hsv: tuple[int, int, int],
    candidates: list[str],
    domains: dict[str, list[dict]],
    *,
    profiled: set[str] | None = None,
) -> str:
    """赢者通吃：返回距 hsv 最近的候选色。

    排序键 (域距离, 非档案色, 色名)——距离优先，并列时有档案（现场实测背书）
    胜，再并列按字母序稳定。candidates 至少 2 个（单认领无需仲裁）。
    """
    profiled = profiled or set()
    return min(candidates, key=lambda c: (hsv_domain_distance(hsv, domains[c]), c not in profiled, c))


__all__ = [
    "ARBITRATE_OVERLAP_RATIO",
    "arbitrate",
    "blurred_hsv",
    "claims_same_block",
    "group_coincident_claims",
    "hsv_domain_distance",
    "median_hsv_in_polygon",
]
