"""任务二方块/框角域数学：yaw 折叠与框角圆均值（ADR 0017 follow-up，issue #679）。

`wrap_yaw_deviation_deg` / `mean_frame_angle_deg` 原属
`embodied_agent/robot/placement_math.py`，因 calibration 侧 5 处消费构成
calibration→robot 同层交叉，按依赖方向规则（规范 §6）下沉到底座。
纯数学（仅依赖 math，ADR 0017）；`embodied_agent/robot/placement_math.py`
自本模块派生再导出。
"""

from __future__ import annotations

import math

# 框角圆均值可信下限：4θ 映射 resultant 长度低于它 = 样本离散到 90° 对称各分支
_MEAN_ANGLE_MIN_RESULTANT = 0.5


def wrap_yaw_deviation_deg(angle_deg: float) -> float:
    """yaw 偏差折叠到 [-45°, 45°)：正方形 90° 对称下的唯一可观测窗口。"""
    folded = math.fmod(angle_deg + 45.0, 90.0) - 45.0
    if folded < -45.0:
        folded += 90.0
    # 浮点边界保护：贴近 ±45°/0° 的读数直接吸附，避免毛刺在两态间跳
    if abs(folded + 45.0) < 1e-9 or abs(folded - 45.0) < 1e-9:
        return -45.0
    if abs(folded) < 1e-12:
        return 0.0
    return folded


def mean_frame_angle_deg(
    angles: list[float], *, min_resultant: float | None = _MEAN_ANGLE_MIN_RESULTANT
) -> float | None:
    """mod 90 折叠框角的圆均值（4θ 映射，90° 周期）。

    ``min_resultant`` 为可信下限：4θ 向量合成的 resultant 长度低于它 = 样本
    离散到 90° 对称各分支，返回 None（诚实声明不可合成，board_pose 既有行为）；
    传 None 关闭守卫、恒返回 float——适用于无冗余度、无可信度通道的场景
    （如 homography 的两个方向估计合成，见 issue #386）。
    """
    if not angles:
        return None
    sin_sum = sum(math.sin(math.radians(4.0 * angle)) for angle in angles)
    cos_sum = sum(math.cos(math.radians(4.0 * angle)) for angle in angles)
    resultant = math.hypot(sin_sum, cos_sum) / len(angles)
    if min_resultant is not None and resultant < min_resultant:
        return None
    return wrap_yaw_deviation_deg(math.degrees(math.atan2(sin_sum, cos_sum)) / 4.0)
