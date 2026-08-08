"""工具尖点标定（TCP）：多姿态压同一固定尖点，解法兰系杯尖向量 t̄（issue #291）。

物理模型：吸盘（含软壁）是法兰系固结刚体，杯尖在法兰系的位置向量 t̄ 是常量。
同一固定尖点 p，第 i 次压点满足 ``F_i + R(A_i)·t̄ = p``（F_i 为压点时刻法兰位置，
A_i 为姿态）。≥3 个充分不同的姿态（roll/pitch 各甩 10°+）最小二乘解出 t̄ 与 p，
全程 GETPOSE 自标定，无需量具。

纯 yaw 差异保 ẑ 不可解 t̄ 轴向分量——姿态多样性校验（堆叠雅可比最小奇异值）
天然拒绝纯 yaw/近似同姿态压点集。残差 RMS 超限 = 压点没压准或尖点被动过，拒绝落盘。

用途：九点标定 anchor 写图时按锚点姿态把「法兰 XY」补偿为「杯尖（物块中心）XY」，
消除斜杯对尖造成的地图基准偏差（抓取压角根因）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from embodied_agent.calibration.placement import _rotate_vector
from embodied_agent.robot.pose import RobotPose

# 最少压点数：6 未知量（t̄ + p）每点 3 方程，2 点理论可解但条件数差，3 点起收
MIN_TIP_PRESSES = 3
# 姿态多样性下限（堆叠雅可比最小奇异值）：纯 yaw/近似同姿态压点集奇异，拒解
_MIN_SINGULAR_VALUE = 0.05
# 残差 RMS 上限（米）：超限 = 压点没压准/尖点被碰动，数据不可信，拒绝落盘
MAX_RESIDUAL_RMS_M = 0.003


class ToolTipSolveError(ValueError):
    """尖点解算可展示业务错误（压点不足/姿态退化/残差超限）。"""


@dataclass(frozen=True)
class ToolTipResult:
    """尖点标定结果：t̄ 法兰系杯尖向量（米）；point 尖点世界坐标（诊断用）。"""

    tool_tip: tuple[float, float, float]
    point: tuple[float, float, float]
    residual_rms_mm: float
    presses: int


def _rotation_matrix(quaternion: tuple[float, float, float, float]) -> np.ndarray:
    """四元数 → 旋转矩阵（复用 _rotate_vector 旋三个基矢，与全库旋转口径单点一致）。"""
    columns = [_rotate_vector(quaternion, basis) for basis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))]
    return np.asarray(columns, dtype=np.float64).T


def solve_tool_tip(poses: list[RobotPose]) -> ToolTipResult:
    """由 ≥3 个不同姿态的压点位姿最小二乘解 t̄：``R_i·t̄ − p = −F_i``。"""
    if len(poses) < MIN_TIP_PRESSES:
        raise ToolTipSolveError(f"尖点标定至少需要 {MIN_TIP_PRESSES} 次压点（当前 {len(poses)} 次）")
    blocks = []
    rhs = []
    for pose in poses:
        rotation = _rotation_matrix(pose.quaternion)
        blocks.append(np.hstack([rotation, -np.eye(3)]))
        rhs.append(-np.asarray([pose.x, pose.y, pose.z], dtype=np.float64))
    matrix = np.vstack(blocks)
    target = np.concatenate(rhs)
    solution, _residuals, _rank, singular_values = np.linalg.lstsq(matrix, target, rcond=None)
    if float(singular_values[-1]) < _MIN_SINGULAR_VALUE:
        raise ToolTipSolveError(
            "压点姿态差异不足：请在压点间做 roll/pitch 各 10° 以上的姿态变化（纯 yaw 变化无法解算）"
        )
    tip = tuple(float(value) for value in solution[:3])
    point = tuple(float(value) for value in solution[3:])
    residuals = (matrix @ solution - target).reshape(len(poses), 3)
    residual_rms_m = math.sqrt(float(np.mean(np.sum(residuals**2, axis=1))))
    if residual_rms_m > MAX_RESIDUAL_RMS_M:
        raise ToolTipSolveError(
            f"压点残差 {residual_rms_m * 1000.0:.1f}mm 超限（{MAX_RESIDUAL_RMS_M * 1000.0:.0f}mm）："
            "压点没压准或尖点被碰动，请重新压点"
        )
    return ToolTipResult(
        tool_tip=tip,
        point=point,
        residual_rms_mm=residual_rms_m * 1000.0,
        presses=len(poses),
    )


def tip_offset_world(quaternion: tuple[float, float, float, float], tool_tip: tuple[float, float, float]) -> tuple:
    """指定姿态下杯尖相对法兰中心的世界系偏移 ``R(A)·t̄``（anchor 补偿用）。"""
    return _rotate_vector(quaternion, tool_tip)


__all__ = [
    "MAX_RESIDUAL_RMS_M",
    "MIN_TIP_PRESSES",
    "ToolTipResult",
    "ToolTipSolveError",
    "solve_tool_tip",
    "tip_offset_world",
]
