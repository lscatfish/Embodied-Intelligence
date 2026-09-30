# SPDX-License-Identifier: Apache-2.0
"""任务二方块/框角域数学：yaw 折叠、框角圆均值与框角规范角（ADR 0017 follow-up，issue #679/#717）。

`wrap_yaw_deviation_deg` / `mean_frame_angle_deg` 原属
`embodied_agent/robot/placement_math.py`，因 calibration 侧 5 处消费构成
calibration→robot 同层交叉，按依赖方向规则（规范 §6）下沉到底座。
`canonical_angle_from_corners`（前两者的组合）原同样属于该模块，因相机
能力独立成 `embodied_agent/camera` 模块（issue #717）而其数学内核禁止
领域层 import，一并下沉（camera/vision 消费方直连底座）。纯数学
（仅依赖 math，ADR 0017）。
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


def canonical_angle_from_corners(world_pts: list[tuple[float, float]]) -> float:
    """世界系 4 角点（顺序连成四边形）→ 规范角（度，恒在 [-45°, 45°)）。

    正方形 90° 旋转对称：两对平行边各自向量平均得两个方向估计（对边相消即
    角点噪声对消），mod 90 折叠后用 4θ 圆平均合成，消灭 minAreaRect 的 w/h
    交换歧义（issue #261）。HomographyModel 与 GlobalCameraModel 的角解算
    共用本实现（单一实现纪律，issue #590）。
    """
    edge1 = (
        (world_pts[1][0] - world_pts[0][0]) - (world_pts[3][0] - world_pts[2][0]),
        (world_pts[1][1] - world_pts[0][1]) - (world_pts[3][1] - world_pts[2][1]),
    )
    edge2 = (
        (world_pts[2][0] - world_pts[1][0]) - (world_pts[0][0] - world_pts[3][0]),
        (world_pts[2][1] - world_pts[1][1]) - (world_pts[0][1] - world_pts[3][1]),
    )
    a1 = wrap_yaw_deviation_deg(math.degrees(math.atan2(edge1[1], edge1[0])))
    a2 = wrap_yaw_deviation_deg(math.degrees(math.atan2(edge2[1], edge2[0])))
    # 4θ 圆平均：折叠边界（±45°）附近直接算术平均会被回绕污染；
    # 仅 2 个方向估计、无冗余度，且下游无可信度通道，故显式关闭守卫
    # （min_resultant=None，issue #386），返回值恒非 None
    merged = mean_frame_angle_deg([a1, a2], min_resultant=None)
    assert merged is not None
    return merged
