# SPDX-License-Identifier: Apache-2.0
"""斜角自检纯数学（issue #1863）：锚定世界系常量偏移 e 的 2×2 精确反解。

误差链（2026-09-18 实证，见 issue #1863 证据包）：锚定靠人工触摸标定块顶面，
对心误差 3~5mm 作为常向量 e 烘进模型世界系（世界原点 = 锚定触摸法兰读数）。
此后视觉测量全带 +e；抓取吸盘落在块真心 −e 处（偏心持有）；放置时工具从
块源角 α 转回观察位姿态 β，偏心块绕工具轴摆动，落点残差：

    r = M′ − M_t = (I − Rz(β−α))·e

α≈0 时两端相消不可见，|α| 大时按杠杆 ``2|sin((β−α)/2)|`` 暴露。自检舞步
（抓起 → 以 β 放回原位 → 复检）测得 r 后，e 有 2×2 精确解（无迭代无最小
二乘）；两次测量同模型同姿态，e 在差分中相消——r 即真实位移，无需真值标定。

本模块只放纯数学（L0 直测）；自检舞步编排（SelfCheckStep）在 sweep.py
（与 locate/sweep/review 同族的序列步骤）。
"""

from __future__ import annotations

import math

# 不可解杠杆下限：det = 4sin²(δ/2) = lever²，杠杆小于该值时残差以 e 为噪声
# 放大（e 解算噪声 ≈ 测量噪声 / lever），显式拒解不猜。
MIN_SOLVABLE_LEVER = 0.1


def _wrap_difference_deg(alpha_deg: float, beta_deg: float) -> float:
    """δ = β − α 归一化到 (−90°, 90°]。

    先按 360° 折入 (−180°, 180°]（消除 rz 读数绕圈表示差，如 355° 与 −5°）；
    再按 ±180° 折入 (−90°, 90°]。第二步是正方形 90° 旋转对称下的族表示归一：
    本流程的抓取角恒取就近对正族（|β−α| ≤ 45°，预旋最多 +40° ≤ 85°），
    生产域内两种折法逐位一致；域外输入（|δ| > 90°）意味着调用方给出的是
    非就近族成员表示，按族等价折回近端（杠杆随近端差计——宁可判不可解，
    不把远端差当成可观测量）。
    """
    delta = (beta_deg - alpha_deg + 180.0) % 360.0 - 180.0
    if delta <= -90.0:  # (−180°, −90°) 折 +180°
        delta += 180.0
    elif delta > 90.0:  # (90°, 180°] 折 −180°
        delta -= 180.0
    return delta


def swing_lever(alpha_deg: float, beta_deg: float) -> float:
    """摆动杠杆 2|sin((β−α)/2)|：单位偏移 |e|=1 在残差方向的放大倍数。

    α=45° → 0.77（就近对正族内最优），α=20° → 0.35，α=0 → 0（不可观测）。
    角度差经 _wrap_difference_deg 同一归一（与 solve_world_offset 同口径）。
    """
    delta = _wrap_difference_deg(alpha_deg, beta_deg)
    return 2.0 * abs(math.sin(math.radians(delta) / 2.0))


def solve_world_offset(alpha_deg: float, beta_deg: float, residual_xy_mm: tuple[float, float]) -> tuple[float, float]:
    """由自检残差反解锚定世界系常量偏移 e（mm）。

    e = (I − Rz(δ))⁻¹·r，δ = β − α（wrap 到 (−90°, 90°]）：

        I − Rz(δ) = [[1−c,  s], [−s, 1−c]]，c = cosδ, s = sinδ
        det = (1−c)² + s² = 4sin²(δ/2)
        e  = 1/det · [(1−c)·rx − s·ry,  s·rx + (1−c)·ry]

    杠杆（det 的平方根）< MIN_SOLVABLE_LEVER 时矩阵病态，抛 ValueError
    （不可解，调用方应先经预旋摆放把杠杆抬起来，见 SelfCheckStep）。

    2026-09-18 真实六步回归口径（tests/embodied_agent/calibration/
    test_homography_selfcheck.py）：β≈0、α=44.29° 时残差 (−1.32,−1.98)mm
    反解 e=(−3.10, +0.63)mm，与锚定记录偏移 (−3.06, +0.69)mm 一致。
    """
    delta_deg = _wrap_difference_deg(alpha_deg, beta_deg)
    delta = math.radians(delta_deg)
    cos_d = math.cos(delta)
    sin_d = math.sin(delta)
    det = 4.0 * math.sin(delta / 2.0) ** 2
    if math.sqrt(det) < MIN_SOLVABLE_LEVER:
        raise ValueError(
            f"斜角自检不可解：杠杆 {math.sqrt(det):.3f} < {MIN_SOLVABLE_LEVER}"
            f"（α={alpha_deg:.1f}°, β={beta_deg:.1f}°, |β−α|={abs(delta_deg):.1f}° 过小，"
            "请先经预旋摆放加大抓取角差再自检）"
        )
    rx, ry = residual_xy_mm
    one_minus_c = 1.0 - cos_d
    ex = (one_minus_c * rx - sin_d * ry) / det
    ey = (sin_d * rx + one_minus_c * ry) / det
    return (ex, ey)


__all__ = [
    "MIN_SOLVABLE_LEVER",
    "solve_world_offset",
    "swing_lever",
]
