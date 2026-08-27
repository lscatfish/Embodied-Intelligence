# SPDX-License-Identifier: Apache-2.0
"""扫点可达性判定（纯函数，issue #632）。

多高度标定扫点目标 = 观察位 + 网格偏移，步长按档位距离比例放大（#590）——
放大后的高档角点可能超出 AUBO-i5 工作半径，真机表现为控制器 MOVEJ 返回
ERROR,IK_FAIL（现场：档 3 角点距基座 0.9007m > 半径 0.8865m，首点必现失败）。

两层消费同一判定（issue #632 讨论）：

- anchor 后硬闸（homography/sweep._anchor）：全部参数已知，逐点精确判定，
  不过闸不开扫，错误信息附带最大可用步长；
- 保存标定观察位软警告（gui zones/save）：anchor 未知，用估计值（平面存档
  槽底 + 块边长，缺档退观察位下方 ESTIMATED_ANCHOR_DROP_M）走同一判定。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from embodied_agent.calibration.homography.grid_shapes import GridShape
from robot_protocol.limits import AUBO_I5_WORK_RADIUS_M
from robot_protocol.pose import RobotPose

# 可达判定余量：真机实测可达边界落在 0.865~0.901m 区间（issue #632：0.8652m
# 成功 / 0.9007m IK_FAIL），贴半径的点（如 0.8832m）未经现场验证，按 10mm
# 余量一并拦下
SWEEP_REACH_MARGIN_M = 0.01
# 扫点步长缺省（与前端 start 表单缺省一致的基准值，保存时预警用）
DEFAULT_GRID_STEP_MM = 40.0
# anchor 高度未知时的估计缺省：观察位下方该距离（与会话步长公式的 fallback 同源）
ESTIMATED_ANCHOR_DROP_M = 0.35


@dataclass(frozen=True)
class SweepViolation:
    """单个超出工作半径的扫点目标。"""

    tier_index: int
    point_index: int
    x: float
    y: float
    z: float
    distance_m: float


def parse_tier_raises(raw: str) -> tuple[float, ...]:
    """解析 camera_tier_raises_m 配置（逗号分隔，去重升序；≥2 档且首档为 0）。"""
    try:
        raises = tuple(sorted({float(value) for value in str(raw).split(",") if str(value).strip()}))
    except ValueError as exc:
        raise ValueError(f"配置 camera_tier_raises_m 解析失败: {raw!r}") from exc
    if len(raises) < 2 or raises[0] != 0.0:
        raise ValueError("多高度标定至少需要 2 档，且第 0 档必须是标准高度（抬升 0）")
    return raises


def tier_step_m(
    grid_step_mm: float,
    obs_z: float,
    anchor_z: float,
    raises_m: tuple[float, ...],
    tier_index: int,
    *,
    scale: float = 0.0,
) -> float:
    """当前档步长（米）：基础步长 × 放大倍率（保持画面覆盖）。

    scale=0（默认配置）按几何距离比自动放大（抬高档距锚点更远、相似三角形）；
    scale>0 为固定倍率覆盖（US23 物理常数进配置）。
    """
    tier_z = obs_z + raises_m[tier_index]
    base_distance = (obs_z + raises_m[0]) - anchor_z
    distance = tier_z - anchor_z
    ratio = scale if scale > 1e-9 else (distance / base_distance if base_distance > 1e-6 else 1.0)
    return (grid_step_mm / 1000.0) * ratio


def find_unreachable(
    obs: RobotPose,
    anchor_z: float,
    *,
    grid_step_mm: float,
    grid_step_y_mm: float | None = None,
    raises_m: tuple[float, ...],
    shape: GridShape,
    scale: float = 0.0,
    radius_m: float = AUBO_I5_WORK_RADIUS_M,
    margin_m: float = SWEEP_REACH_MARGIN_M,
) -> list[SweepViolation]:
    """逐档逐点判定扫点目标可达性（距离 = 目标法兰位姿到基座原点的欧氏距离）。

    grid_step_y_mm 缺省 None = 与 X 同步长（正方形网格，旧语义零变化）；
    issue #670 期 2 双步长（可变长宽比）时 Y 步长独立放大。
    """
    step_y_mm = grid_step_mm if grid_step_y_mm is None else grid_step_y_mm
    limit_m = radius_m - margin_m
    violations: list[SweepViolation] = []
    for tier_index in range(len(raises_m)):
        step_x = tier_step_m(grid_step_mm, obs.z, anchor_z, raises_m, tier_index, scale=scale)
        step_y = tier_step_m(step_y_mm, obs.z, anchor_z, raises_m, tier_index, scale=scale)
        tier_z = obs.z + raises_m[tier_index]
        for point_index, (dx, dy) in enumerate(shape.offsets(step_x, step_y)):
            x, y = obs.x + dx, obs.y + dy
            distance = math.sqrt(x * x + y * y + tier_z * tier_z)
            if distance > limit_m:
                violations.append(SweepViolation(tier_index, point_index, x, y, tier_z, distance))
    return violations


def max_grid_step_mm(
    obs: RobotPose,
    anchor_z: float,
    *,
    grid_step_mm: float,
    raises_m: tuple[float, ...],
    shape: GridShape,
    grid_step_y_mm: float | None = None,
    scale: float = 0.0,
    radius_m: float = AUBO_I5_WORK_RADIUS_M,
    margin_m: float = SWEEP_REACH_MARGIN_M,
) -> float | None:
    """全档全点可达的最大基础 X 步长（mm）；观察位自身越界时返回 None。

    各点距离关于步长是凸二次曲线且步长 0 时全部可达（= 观察位自身），故
    「无越界」的步长区间从 0 连续延伸到一个上确界，二分求解。双步长时
    X/Y 按 grid_step_y_mm/grid_step_mm 的比例同比缩放，返回 X 的最大值。
    """
    kwargs = {
        "raises_m": raises_m,
        "shape": shape,
        "scale": scale,
        "radius_m": radius_m,
        "margin_m": margin_m,
    }
    # 双步长同比缩放：Y/X 比例恒定，二分 X（step=0 时 Y 同 0，不需特判）
    ratio_y = None if grid_step_y_mm is None else grid_step_y_mm / grid_step_mm

    def _violates(step_x_mm: float) -> bool:
        step_y = None if ratio_y is None else step_x_mm * ratio_y
        return bool(find_unreachable(obs, anchor_z, grid_step_mm=step_x_mm, grid_step_y_mm=step_y, **kwargs))

    if _violates(0.0):
        return None
    lo, hi = 0.0, 1000.0
    if not _violates(hi):
        return hi
    for _ in range(60):
        mid = (lo + hi) / 2.0
        if _violates(mid):
            hi = mid
        else:
            lo = mid
    return lo


def worst_violation(violations: list[SweepViolation]) -> SweepViolation:
    """按距基座距离取最严重的越界点。"""
    return max(violations, key=lambda v: v.distance_m)


def describe_gate_failure(
    violations: list[SweepViolation],
    *,
    waypoint: str,
    grid_step_mm: float,
    max_step_mm: float | None,
    grid_step_y_mm: float | None = None,
    radius_m: float = AUBO_I5_WORK_RADIUS_M,
    margin_m: float = SWEEP_REACH_MARGIN_M,
) -> str:
    """anchor 硬闸的错误文案：越界点 + 最大可用步长 + 出路。

    issue #670 期 2：扫点以归中观察位为基准（块附近），出路不再只指向重示教
    观察位——把标定块往基座方向挪动同样有效（重贴 anchor 即可）。
    """
    worst = worst_violation(violations)
    if grid_step_y_mm is not None and grid_step_y_mm != grid_step_mm:
        step_text = f"步长 X {grid_step_mm:.0f}/Y {grid_step_y_mm:.0f}mm"
        max_text = f"（X 步长最大可用值约 {max_step_mm:.0f}mm）" if max_step_mm is not None else ""
        current = f"当前{step_text}{max_text}。"
    else:
        current = (
            f"当前步长 {grid_step_mm:.0f}mm 的最大可用值约 {max_step_mm:.0f}mm。"
            if max_step_mm is not None
            else f"观察位 {waypoint} 自身已贴近工作半径边界，任何步长都不可扫。"
        )
    parts = [
        f"扫点可达性预检未通过：{len(violations)} 个目标点超出 AUBO-i5 工作半径 "
        f"{radius_m}m（含 {margin_m * 1000:.0f}mm 安全余量），最远 档{worst.tier_index + 1} 点{worst.point_index + 1} "
        f"({worst.x:.3f},{worst.y:.3f},{worst.z:.3f}) 距基座 {worst.distance_m:.4f}m。",
        current,
        f"请调小步长/行列或调低配置 camera_tier_raises_m 后取消并重开会话（步长/行列变化"
        f"必须重开）；把标定块/观察位 {waypoint} 往基座方向挪动同样有效（issue #734：anchor"
        " 由 start 前置记录，挪块后须取消重开以重新记录）",
    ]
    return "".join(parts)


def describe_save_warning(
    violations: list[SweepViolation],
    *,
    anchor_z: float,
    grid_step_mm: float = DEFAULT_GRID_STEP_MM,
    max_step_mm: float | None,
    radius_m: float = AUBO_I5_WORK_RADIUS_M,
    margin_m: float = SWEEP_REACH_MARGIN_M,
) -> str:
    """保存观察位软警告文案（anchor 为估计值，措辞保持"可能"）。"""
    worst = worst_violation(violations)
    parts = [
        f"观察位已保存，但按默认参数（步长 {grid_step_mm:.0f}mm）估算扫点：{len(violations)} 个点"
        f"可能超出 AUBO-i5 工作半径（最远 档{worst.tier_index + 1} 点{worst.point_index + 1} "
        f"距基座约 {worst.distance_m:.3f}m，边界 {radius_m}m 含 {margin_m * 1000:.0f}mm 余量）。"
    ]
    if max_step_mm is not None:
        parts.append(f"最大可用步长约 {max_step_mm:.0f}mm；")
    parts.append(
        f"若用该点位做相机标定，请调小步长/档位或重示教更近的观察位（anchor 高度按 {anchor_z:.3f}m 估算，仅供参考）。"
    )
    return "".join(parts)


__all__ = [
    "AUBO_I5_WORK_RADIUS_M",
    "DEFAULT_GRID_STEP_MM",
    "ESTIMATED_ANCHOR_DROP_M",
    "SWEEP_REACH_MARGIN_M",
    "SweepViolation",
    "describe_gate_failure",
    "describe_save_warning",
    "find_unreachable",
    "max_grid_step_mm",
    "parse_tier_raises",
    "tier_step_m",
    "worst_violation",
]
