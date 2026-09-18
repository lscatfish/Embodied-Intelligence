# SPDX-License-Identifier: Apache-2.0
"""斜角自检测试（issue #1863）：L0 纯数学回归 + 会话序列集成。

- L0：solve_world_offset / swing_lever 的 2026-09-18 真实六步回归（锚定记录
  偏移 (−3.06, +0.69)mm 实证）、wrap 归一与不可解拒解；
- L1：SelfCheckStep 会话集成（会话内抓放舞步 + 偏移自动校正 + 发布闸）在
  test_homography_selfcheck_session.py（替身伪造 I/O 与物理世界，不复刻生产数学）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

# tests/vision 目录入 sys.path（camera_model_testkit 共享符号，同目录先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from embodied_agent.calibration.homography.selfcheck import (  # noqa: E402
    MIN_SOLVABLE_LEVER,
    solve_world_offset,
    swing_lever,
)

# 2026-09-18 现场六步（β≈0，issue #1863 证据包 analysis/placement_residuals.json）：
# (α°, 复检残差 r mm)——红/绿/橙/黄/紫/青六块，模型预测与实测差全部 <0.05mm
_REAL_SIX_STEPS: tuple[tuple[float, tuple[float, float]], ...] = (
    (44.29, (-1.32, -1.98)),
    (12.51, (-0.23, -0.65)),
    (-1.84, (0.04, 0.07)),
    (41.24, (-1.09, -1.86)),
    (-13.95, (0.07, 0.77)),
    (19.42, (-0.39, -1.00)),
)


def _forward_residual(alpha_deg: float, beta_deg: float, e_xy_mm: tuple[float, float]) -> tuple[float, float]:
    """正向物理模型 r = (I − Rz(β−α))·e（独立推导：块偏心随工具轴摆动的刚体运动，
    与生产 solve_world_offset 的逆向解不共享实现——本函数是 oracle 不是复刻）。"""
    delta = math.radians(beta_deg - alpha_deg)
    cos_d, sin_d = math.cos(delta), math.sin(delta)
    ex, ey = e_xy_mm
    return (ex - (cos_d * ex - sin_d * ey), ey - (sin_d * ex + cos_d * ey))


# ─── L0：纯数学 ───


def test_swing_lever_values():
    """杠杆口径：α=45° → 0.77（族内最优）、20° → 0.35、对齐 → 0。"""
    assert swing_lever(45.0, 0.0) == pytest.approx(2.0 * math.sin(math.radians(45.0) / 2.0))
    assert swing_lever(45.0, 0.0) == pytest.approx(0.7654, abs=1e-4)
    assert swing_lever(20.0, 0.0) == pytest.approx(0.3473, abs=1e-4)
    assert swing_lever(7.0, 7.0) == pytest.approx(0.0, abs=1e-12)
    # 杠杆只依赖角差（就近对正族内 |δ|≤45° 恒成立）
    assert swing_lever(100.0, 55.0) == pytest.approx(swing_lever(45.0, 0.0))


def test_swing_lever_wraps_degree_representation():
    """rz 读数绕圈表示（355° vs −5°）不影响杠杆——360° 归一。"""
    assert swing_lever(-5.0, 0.0) == pytest.approx(swing_lever(355.0, 0.0))


def test_real_six_steps_solve_e_consistent():
    """真实六步回归（|α|≥12° 的五步）：逐步反解 e 全部落在锚定记录偏移邻域
    (−3.2..−2.9, +0.4..+0.9)mm——与 2026-09-18 锚定记录 (−3.06, +0.69)mm 一致。"""
    solved = []
    for alpha, residual in _REAL_SIX_STEPS:
        if abs(alpha) < 12.0:
            continue  # 杠杆不足的步不可解（橙块 α≈0，近平移不可观测，证据包已排除）
        ex, ey = solve_world_offset(alpha, 0.0, residual)
        assert -3.2 < ex < -2.9, f"α={alpha}: ex={ex}"
        assert 0.4 < ey < 0.9, f"α={alpha}: ey={ey}"
        solved.append((ex, ey))
    assert len(solved) == 5


def test_real_six_steps_mean_e_predicts_all_residuals():
    """五步均值 e 前向预测全部六步残差 ≤0.2mm（含不可解的 α=−1.84° 步）——
    偏心-摆动模型对全场数据的解释力（免真值标定的自洽闭环）。"""
    solved = [solve_world_offset(alpha, 0.0, r) for alpha, r in _REAL_SIX_STEPS if abs(alpha) >= 12.0]
    mean_e = (
        sum(e[0] for e in solved) / len(solved),
        sum(e[1] for e in solved) / len(solved),
    )
    for alpha, residual in _REAL_SIX_STEPS:
        predicted = _forward_residual(alpha, 0.0, mean_e)
        error = math.hypot(predicted[0] - residual[0], predicted[1] - residual[1])
        assert error <= 0.2, f"α={alpha}: 预测 {predicted} vs 实测 {residual}（偏差 {error:.3f}mm）"


def test_solve_and_forward_roundtrip():
    """逆解 × 正向模型互逆（生产域 |β−α| ≤ 90° 内的任意角差/偏移，闭式 oracle）。"""
    for alpha, beta in ((44.0, 0.0), (-13.95, 0.0), (30.0, -50.0), (85.0, 3.0)):
        e_true = (-3.06, 0.69)
        residual = _forward_residual(alpha, beta, e_true)
        e_solved = solve_world_offset(alpha, beta, residual)
        assert e_solved == pytest.approx(e_true, abs=1e-9)


def test_solve_unsolvable_lever_raises():
    """α=−1.84° 步杠杆 0.032 < 0.1 → 不可解显式拒解（不放大噪声猜值）。"""
    assert swing_lever(-1.84, 0.0) < MIN_SOLVABLE_LEVER
    with pytest.raises(ValueError, match="不可解"):
        solve_world_offset(-1.84, 0.0, (0.04, 0.07))


def test_solve_wraps_degree_representation():
    """360° 绕圈表示等价：solve(320, 5) ≡ solve(−40, 5)（rz 读数规范化）。"""
    r = (-0.5, -0.8)
    assert solve_world_offset(320.0, 5.0, r) == pytest.approx(solve_world_offset(-40.0, 5.0, r))
