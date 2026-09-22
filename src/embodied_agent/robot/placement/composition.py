# SPDX-License-Identifier: Apache-2.0
"""放置位姿纯合成：集中维护校正栈的施加顺序与坐标系。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from embodied_agent.robot.placement.math import (
    CarriedOrientation,
    PickTarget,
    grip_eccentricity_offset_xy,
    nearest_square_alignment_rad,
)
from robot_protocol.compensation_math import (
    RigidCorrection,
    ToolPushCorrection,
    apply_correction,
    apply_world_compensation,
)
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose, rpy_to_quaternion


@dataclass(frozen=True)
class PlacementCorrectionStack:
    """一次放置使用的完整校正栈，字段顺序即施加顺序。

    ADR 0013：人工六自由度 ΔT_mean 已退出生产热路（存量折算进垂直度/共享 yaw/
    工具推压/高度偏移四个 owner），本栈不再携带该层。
    """

    verticality_correction: RigidCorrection = field(default_factory=RigidCorrection)
    # 放置高度偏移（ADR 0013）：ΔT_mean 唯一保留的独立 Z 通道，世界系直接加到最后
    place_height_offset_m: float = 0.0
    # 共享学习 yaw（v6 单层），世界系左乘；板 yaw 通道已随 #1892 退役——
    # 放置 rz 改用槽实测角（compose_raw_place_pose），板转角由槽角新鲜实测承载，
    # 叠加板 yaw 会双重修正；板 yaw 事实仍留在补偿经验（缺测传播/守卫比对用）
    learned_yaw_deg: float = 0.0
    tool_push_correction: ToolPushCorrection = field(default_factory=ToolPushCorrection)
    # 杯尖水平偏心 w（双触测量，issue #658）：仅抓取回退消费（随抓取 rz 旋转的
    # 偏心按 [Rz(rz_ref)−Rz(rz_pick)]·w 回退法兰指令 XY）；随相机模型发布/指纹链更新
    grip_eccentricity_xy: tuple[float, float] = (0.0, 0.0)

    def without_compensation(self) -> PlacementCorrectionStack:
        """保留垂直度、高度偏移与杯尖偏心（几何层），显式关闭学习 yaw 与工具推压经验。"""
        return PlacementCorrectionStack(
            verticality_correction=self.verticality_correction,
            place_height_offset_m=self.place_height_offset_m,
            grip_eccentricity_xy=self.grip_eccentricity_xy,
        )


def compose_raw_place_pose(target: PickTarget, verticality_correction: RigidCorrection) -> RobotPose:
    """合成 N 点理论法兰位姿，并以局部右乘施加垂直度校正。

    放置 rz = 目标角对拍照位姿 rz 的就近对正（issue #1892）：槽实测角是每轮
    建图的新鲜事实，托盘摆角经此进入执行链（旧设计锁拍照位姿 rz，槽角被丢弃，
    托盘摆 +3° 时块全部扭着入槽）；就近对正保留行进旋转恒 ≤45° 性质。目标角
    缺信息（0° 且航点 yaw ≡ 0° mod 90）时与旧锁 rz 行为逐位一致。
    """
    capture = target.capture_pose
    rz_rad = nearest_square_alignment_rad(math.radians(target.angle_deg), capture.rz)
    quaternion = rpy_to_quaternion(capture.rx, capture.ry, rz_rad)
    raw = RobotPose(
        x=target.x,
        y=target.y,
        z=target.z,
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )
    return apply_correction(raw, verticality_correction)


def compose_place_pose(target: PickTarget, stack: PlacementCorrectionStack) -> RobotPose:
    """按局部校正、世界 yaw、工具推压 XY、高度偏移顺序合成最终放置位姿。

    垂直度是法兰局部系刚体校正，使用右乘；学习 yaw 世界系左乘（板 yaw 不再
    参与放置合成，见 PlacementCorrectionStack 字段注）。工具推压补偿最后读取
    已完成所有 yaw 修正的姿态，再从放置朝向系转换为世界 XY，保证 wrap90 等价
    分支与真实推压方向一致（issue #328）。
    高度偏移是世界系标量，与姿态解耦，最后直接加（ADR 0013）。
    """
    pose = compose_raw_place_pose(target, stack.verticality_correction)
    yaw_deg = stack.learned_yaw_deg
    if yaw_deg != 0.0:
        pose = apply_world_compensation(pose, dx_m=0.0, dy_m=0.0, yaw_deg=yaw_deg)
    if stack.tool_push_correction.magnitude_m() > 0.0:
        dx_m, dy_m = stack.tool_push_correction.to_world_xy(pose.quaternion)
        pose = apply_world_compensation(pose, dx_m=dx_m, dy_m=dy_m, yaw_deg=0.0)
    if stack.place_height_offset_m != 0.0:
        pose = RobotPose(
            x=pose.x,
            y=pose.y,
            z=pose.z + stack.place_height_offset_m,
            qw=pose.qw,
            qx=pose.qx,
            qy=pose.qy,
            qz=pose.qz,
        )
    return pose


def compose_oriented_place_pose(
    target: PickTarget, carried: CarriedOrientation, stack: PlacementCorrectionStack
) -> RobotPose:
    """叠放定向放置位姿纯合成（工包 E，issue #1814）。

    施加内容（按序）：

    1. ``ΔRz = wrap90(target.angle − source.angle)``：物块随法兰刚体跟随，
       绕世界 Z 的剩余旋转（模 90 就近，恒 ≤45°）把块边对齐承载块当前观测角——
       旋转绕世界 Z，杯轴垂直性不被破坏；
    2. base = ``carried.grasp_pose`` 平移到目标 xy/z：姿态整块沿用 pick 后实测
       抓取姿态（已含就近对正与垂直度 ΔR），**不施加第二次垂直度**；
    3. 杯尖偏心回退一次：``[Rz(目标曝光参考) − Rz(最终法兰)]·w``（与抓取侧
       ``compute_pick_target`` 同一公式，基准取目标观测的拍照 rz）；
    4. ``place_height_offset_m``：几何高度偏移，世界系标量最后直接加。

    刻意不施加（叠放语义下无意义或有害）：板安全 yaw 与槽位学习 yaw（槽位
    经验对自由承载块无效）、工具推压经验（叠放无槽壁推压场景）、第二次垂直度。
    target.z 为接触口径米（build_stack_target 的 S+2H），不再叠加工具长度。
    """
    delta = wrap_yaw_deviation_deg(target.angle_deg - carried.source_angle_deg)
    base = replace(carried.grasp_pose, x=target.x, y=target.y, z=target.z)
    pose = apply_world_compensation(base, dx_m=0.0, dy_m=0.0, yaw_deg=delta)
    dx, dy = grip_eccentricity_offset_xy(stack.grip_eccentricity_xy, target.capture_pose.rz, pose.rz)
    return replace(pose, x=pose.x + dx, y=pose.y + dy, z=pose.z + stack.place_height_offset_m)
