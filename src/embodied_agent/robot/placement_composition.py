"""放置位姿纯合成：集中维护校正栈的施加顺序与坐标系。"""

from __future__ import annotations

from dataclasses import dataclass, field

from embodied_agent.calibration.compensation import (
    CompensationDeviation,
    ToolPushCorrection,
    apply_world_compensation,
)
from embodied_agent.calibration.placement import RigidCorrection, apply_correction
from embodied_agent.robot.pose import PickTarget, RobotPose, rpy_to_quaternion


@dataclass(frozen=True)
class PlacementCorrectionStack:
    """一次放置使用的完整校正栈，字段顺序即施加顺序。"""

    verticality_correction: RigidCorrection = field(default_factory=RigidCorrection)
    placement_correction: RigidCorrection = field(default_factory=RigidCorrection)
    global_compensation: CompensationDeviation = field(default_factory=CompensationDeviation)
    tray_compensation: CompensationDeviation = field(default_factory=CompensationDeviation)
    tool_push_correction: ToolPushCorrection = field(default_factory=ToolPushCorrection)
    # 工具尖点 t̄（issue #291）：法兰系杯尖向量，抓取位姿杯尖回退用；None = 未标定不补偿
    tool_tip: tuple[float, float, float] | None = None

    def without_compensation(self) -> PlacementCorrectionStack:
        """保留垂直度、人工放置校正与工具几何，显式关闭两层经验补偿。"""
        return PlacementCorrectionStack(
            verticality_correction=self.verticality_correction,
            placement_correction=self.placement_correction,
            tool_tip=self.tool_tip,
        )


def compose_raw_place_pose(target: PickTarget, verticality_correction: RigidCorrection) -> RobotPose:
    """合成 N 点理论法兰位姿，并以局部右乘施加垂直度校正。"""
    capture = target.capture_pose
    quaternion = rpy_to_quaternion(capture.rx, capture.ry, capture.rz)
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
    """按局部校正、世界 yaw/旧 XY、工具推压 XY 顺序合成最终放置位姿。

    前两层是法兰局部系刚体校正，使用右乘；旧双层经验仍按世界系施加以保持
    兼容。工具推压补偿最后读取已完成所有 yaw 修正的姿态，再从放置朝向系转换
    为世界 XY，保证 wrap90 等价分支与真实推压方向一致（issue #328）。
    """
    pose = compose_raw_place_pose(target, stack.verticality_correction)
    pose = apply_correction(pose, stack.placement_correction)
    for deviation in (stack.global_compensation, stack.tray_compensation):
        if deviation.magnitude_m() > 0.0 or deviation.yaw_deg != 0.0:
            pose = apply_world_compensation(
                pose,
                dx_m=deviation.dx_m,
                dy_m=deviation.dy_m,
                yaw_deg=deviation.yaw_deg,
            )
    if stack.tool_push_correction.magnitude_m() > 0.0:
        dx_m, dy_m = stack.tool_push_correction.to_world_xy(pose.quaternion)
        pose = apply_world_compensation(pose, dx_m=dx_m, dy_m=dy_m, yaw_deg=0.0)
    return pose
