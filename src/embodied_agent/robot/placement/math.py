# SPDX-License-Identifier: Apache-2.0
"""任务域位姿概念：视觉→机器人数据契约 PickTarget 与就近对正/杯尖偏心数学。

协议原语（`RobotPose`、四元数/RPY 数学原语）已迁入中立底座包
`robot_protocol.pose`（ADR 0017），本模块承载非协议原语的任务域内容：
`PickTarget`（视觉→机器人的数据契约）、`CarriedOrientation`（持块姿态记录，
工包 E issue #1814）、就近对正与杯尖偏心数学
（`nearest_square_alignment_rad` / `grip_eccentricity_offset_xy`）。
方块/框角域角度数学（`wrap_yaw_deviation_deg` / `mean_frame_angle_deg` /
`canonical_angle_from_corners`）唯一实现地在 `robot_protocol.placement_math`
（issue #679 下沉前两者、#717 下沉框角规范角——相机能力独立成
`embodied_agent/camera` 模块后其数学内核直连底座），全仓消费方直连底座。
自 `robot/pose.py` 改名而来（issue #452），`pose.py` 此文件名已退场。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from robot_protocol.pose import RobotPose


@dataclass
class PickTarget:
    """抓取/放置的绝对坐标目标（视觉 → 机器人的数据契约，按值传递）。

    视觉只输出"物体在绝对空间的哪里"，机器人服务负责合成完整运动位姿。
    本数据类避免 robot 服务对象反向依赖 vision 模块。
    """

    x: float  # 绝对坐标（机器人基坐标系，米）
    y: float
    z: float
    angle_deg: float  # 世界系逆时针正（度）
    capture_pose: RobotPose  # 拍照位姿：提供 Rx/Ry 姿态基准；放置 Rz = 目标角对其 rz 就近对正（ADR 0029/#1892），抓取 Rz 取其 rz 作就近对正参照系（issue #658）

    def __log_summary__(self) -> str:
        """日志摘要：坐标+角度完整（issue #268 角度不得被 repr 截断吃掉）。"""
        return f"{type(self).__name__}({self.x:.4f},{self.y:.4f},{self.z:.4f} @{self.angle_deg:+.2f}°)"


@dataclass(frozen=True)
class CarriedOrientation:
    """持块姿态记录（工包 E，issue #1814）：抓取前精拍角 + pick 后实测法兰位姿。

    - ``source_angle_deg``：抓取前源区精拍的正方形规范角（世界系逆时针正，度）；
    - ``grasp_pose``：pick 完成后抬升保持抓取姿态时的 GETPOSE 实测值（已含
      就近对正与垂直度 ΔR，定向放置据此换算「绕世界 Z 的剩余旋转量」，
      不再施加第二次垂直度）。

    无法获取 GETPOSE 属异常路径（恢复归工包 F），构造方须在持块确认后写入。
    """

    source_angle_deg: float
    grasp_pose: RobotPose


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
    后抓取 rz 逐块变化，杯尖水平偏心 w（双触测量，calibration/tool/math.py，issue #735 拆出）
    随 rz 旋转——按 rz 差回退法兰指令 XY，杯尖才落在视觉目标上。
    """
    dc = math.cos(reference_rz_rad) - math.cos(pick_rz_rad)
    ds = math.sin(reference_rz_rad) - math.sin(pick_rz_rad)
    wx, wy = eccentricity_xy
    return (dc * wx - ds * wy, ds * wx + dc * wy)
