"""坐标解算：向量叠加 + 旋转匹配 + 固定偏移补偿。"""

from __future__ import annotations

import math

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion
from embodied_agent.vision.models import VisionObject


class CoordinateTransform:
    """坐标解算：VM 相机坐标 → 吸盘机器人基坐标。

    核心公式：
        吸盘目标位置 = 拍照时机器人位姿 + VM偏移(mm→m) + 相机→吸盘偏移 + 固定偏移补偿
        吸盘目标姿态 = 拍照位姿的 Rx/Ry + (VM 返回的 Rz + 固定角度补偿)
        Z 轴 = 固定工作高度 + 固定 Z 补偿

    固定偏移补偿（dx/dy/dz/dr）来自校核流程（CalibrationService），
    矫正相机↔吸盘位置差与相机安装↔机器人坐标系偏差，可用 set_offset 热更新。
    """

    def __init__(self, config: AppConfig):
        self._config = config
        self._offset = {
            "dx": config.compensation_dx,
            "dy": config.compensation_dy,
            "dz": config.compensation_dz,
            "dr": config.compensation_dr,
        }

    # ─── 固定偏移（校核结果，热更新） ───

    def set_offset(self, dx: float, dy: float, dz: float = 0.0, dr: float = 0.0) -> None:
        """更新固定偏移补偿（dx/dy/dz 米，dr 度），立即生效。"""
        self._offset = {"dx": dx, "dy": dy, "dz": dz, "dr": dr}

    @property
    def offset(self) -> dict[str, float]:
        """当前生效的固定偏移补偿。"""
        return dict(self._offset)

    # ─── 目标位姿解算 ───

    def compute_pick_target(self, vm_obj: VisionObject, robot_pose: RobotPose) -> RobotPose:
        """计算吸取目标位姿。Rz 匹配方块角度 + 固定角度补偿。"""
        target_x, target_y, target_z = self.camera_to_robot(vm_obj.x, vm_obj.y, robot_pose)

        vm_rz_rad = math.radians(vm_obj.angle + self._offset["dr"])
        qw, qx, qy, qz = rpy_to_quaternion(robot_pose.rx, robot_pose.ry, vm_rz_rad)

        return RobotPose(x=target_x, y=target_y, z=target_z, qw=qw, qx=qx, qy=qy, qz=qz)

    def compute_place_target(self, vm_obj: VisionObject, robot_pose: RobotPose) -> RobotPose:
        """计算放置目标位姿。放置时保持拍照位姿态 + 固定角度补偿。"""
        target_x, target_y, target_z = self.camera_to_robot(vm_obj.x, vm_obj.y, robot_pose)

        rz_rad = robot_pose.rz + math.radians(self._offset["dr"])
        qw, qx, qy, qz = rpy_to_quaternion(robot_pose.rx, robot_pose.ry, rz_rad)

        return RobotPose(x=target_x, y=target_y, z=target_z, qw=qw, qx=qx, qy=qy, qz=qz)

    def camera_to_robot(self, x_mm: float, y_mm: float, robot_pose: RobotPose) -> tuple[float, float, float]:
        """将相机坐标转为机器人基坐标 (x_m, y_m, z_m)。供 VisionObject.to_robot_coords 调用。"""
        rx = robot_pose.x + x_mm / 1000.0 + self._config.camera_to_suction_dx + self._offset["dx"]
        ry = robot_pose.y + y_mm / 1000.0 + self._config.camera_to_suction_dy + self._offset["dy"]
        return (rx, ry, self._config.work_z + self._offset["dz"])


def average_detections(detections: list[VisionObject]) -> tuple[float, float, float]:
    """多次检测结果取平均，减少单次误差。返回 (avg_x_mm, avg_y_mm, avg_angle_deg)。"""
    if not detections:
        return (0.0, 0.0, 0.0)
    n = len(detections)
    avg_x = sum(d.x for d in detections) / n
    avg_y = sum(d.y for d in detections) / n
    avg_angle = sum(d.angle for d in detections) / n
    return (avg_x, avg_y, avg_angle)
