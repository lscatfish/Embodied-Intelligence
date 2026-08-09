"""放置位姿纯合成：集中维护校正栈的施加顺序与坐标系。"""

from __future__ import annotations

from dataclasses import dataclass, field

from embodied_agent.calibration.compensation import CompensationDeviation, apply_world_compensation
from embodied_agent.calibration.placement import RigidCorrection, apply_correction
from embodied_agent.robot.pose import PickTarget, RobotPose, rpy_to_quaternion


@dataclass(frozen=True)
class PlacementCorrectionStack:
    """一次放置使用的完整校正栈，字段顺序即施加顺序。"""

    verticality_correction: RigidCorrection = field(default_factory=RigidCorrection)
    placement_correction: RigidCorrection = field(default_factory=RigidCorrection)
    global_compensation: CompensationDeviation = field(default_factory=CompensationDeviation)
    tray_compensation: CompensationDeviation = field(default_factory=CompensationDeviation)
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
    """按垂直度、人工校正、全局补偿、托盘补偿顺序合成最终放置位姿。

    前两层是法兰局部系刚体校正，使用右乘；后两层是视觉世界系 XY/yaw
    补偿，使用世界 z 左乘。该顺序与 issue #265/#272 的既有生产语义一致。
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
    return pose
