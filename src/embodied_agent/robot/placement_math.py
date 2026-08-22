"""任务域位姿概念：视觉→机器人数据契约 PickTarget 与方块/框角域数学。

协议原语（`RobotPose`、四元数/RPY 数学原语）已迁入中立底座包
`robot_protocol.pose`（ADR 0017），本模块承载非协议原语的任务域内容：
`PickTarget`（视觉→机器人的数据契约）、就近对正与杯尖偏心数学
（`nearest_square_alignment_rad` / `grip_eccentricity_offset_xy`）与
框角规范角解算（`canonical_angle_from_corners`）。
yaw 折叠与框角圆均值（`wrap_yaw_deviation_deg` / `mean_frame_angle_deg`）
已下沉 `robot_protocol.placement_math`（issue #679：calibration 侧 5 处
消费构成同层交叉），本模块自其派生再导出（既有消费方 import 路径不动）。
自 `robot/pose.py` 改名而来（issue #452），`pose.py` 此文件名已退场。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from robot_protocol.placement_math import (  # noqa: F401 - 派生再导出：唯一事实来源在 robot_protocol（issue #679）
    mean_frame_angle_deg,
    wrap_yaw_deviation_deg,
)
from robot_protocol.pose import RobotPose


@dataclass
class PickTarget:
    """抓取/放置的绝对坐标目标（视觉 → 机器人的数据契约，按值传递）。

    视觉只输出"物体在绝对空间的哪里"，机器人服务负责合成完整运动位姿。
    本数据类避免 robot 服务对象反向依赖 vision 模型。
    """

    x: float  # 绝对坐标（机器人基坐标系，米）
    y: float
    z: float
    angle_deg: float  # 世界系逆时针正（度）
    capture_pose: (
        RobotPose  # 拍照位姿：提供 Rx/Ry 姿态基准；放置 Rz 锁取其 rz，抓取 Rz 取其 rz 作就近对正参照系（issue #658）
    )


def nearest_square_alignment_rad(angle_rad: float, reference_rad: float) -> float:
    """正方形 90° 旋转对称下，在 {θ, θ±90°, θ+180°} 中选离 reference 最近的角度（issue #268）。

    四个候选间隔 90° 覆盖整圆，行进旋转恒 ≤45°，消除 >90° 大角度行进的撞击风险；
    等距时保持 θ 不变。物理等价依据：正方形块 90° 对称 + 放置 rz 固定 →
    落点与偏置世界方向与选择无关。（#648 曾删除本函数锁 rz，#658 恢复——锁 rz
    使块源区随机朝向无消角通道直入槽位，yaw 学习前提失效，现场实锤。）
    """

    def _wrapped_distance(candidate: float) -> float:
        return abs((candidate - reference_rad + math.pi) % (2.0 * math.pi) - math.pi)

    best = angle_rad
    best_distance = _wrapped_distance(angle_rad)
    for k in (-1, 1, 2):
        candidate = angle_rad + k * (math.pi / 2.0)
        distance = _wrapped_distance(candidate)
        if distance < best_distance - 1e-12:
            best, best_distance = candidate, distance
    return best


def grip_eccentricity_offset_xy(
    eccentricity_xy: tuple[float, float], reference_rz_rad: float, pick_rz_rad: float
) -> tuple[float, float]:
    """杯尖偏心抓取回退量（issue #658）：[Rz(rz_ref) − Rz(rz_pick)]·w（世界系 XY，米）。

    相机模型世界系 = anchor 触摸（参考姿态 rz_ref，即观察位锁定姿态）下的法兰读数系；
    抓取 rz 等于 rz_ref 时偏心被基准吸收、回退恒零（与锁 rz 行为逐位一致）。就近对正
    后抓取 rz 逐块变化，杯尖水平偏心 w（双触测量，calibration/cup_eccentricity.py）
    随 rz 旋转——按 rz 差回退法兰指令 XY，杯尖才落在视觉目标上。
    """
    dc = math.cos(reference_rz_rad) - math.cos(pick_rz_rad)
    ds = math.sin(reference_rz_rad) - math.sin(pick_rz_rad)
    wx, wy = eccentricity_xy
    return (dc * wx - ds * wy, ds * wx + dc * wy)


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
