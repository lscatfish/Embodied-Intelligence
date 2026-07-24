"""坐标解算：向量叠加 + 旋转匹配。"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion
from embodied_agent.vision.models import VisionObject


class CoordinateTransform:
    """坐标解算：VM 相机坐标 → 吸盘机器人基坐标。

    核心公式：
        吸盘目标位置 = 拍照时机器人位姿 + VM偏移(mm→m) + 相机→吸盘偏移 + 补偿偏移
        吸盘目标姿态 = 拍照位姿的 Rx/Ry + VM 返回的 Rz
        Z 轴 = 固定工作高度
    """

    def __init__(self, config: AppConfig):
        self._config = config

    def compute_pick_target(self, vm_obj: VisionObject, robot_pose: RobotPose) -> RobotPose:
        """计算吸取目标位姿。Rz 匹配方块角度。"""
        target_x = (
            robot_pose.x
            + vm_obj.x / 1000.0
            + self._config.camera_to_suction_dx
            + self._config.compensation_dx
        )
        target_y = (
            robot_pose.y
            + vm_obj.y / 1000.0
            + self._config.camera_to_suction_dy
            + self._config.compensation_dy
        )
        target_z = self._config.work_z

        vm_rz_rad = vm_obj.angle * 3.141592653589793 / 180.0
        qw, qx, qy, qz = rpy_to_quaternion(robot_pose.rx, robot_pose.ry, vm_rz_rad)

        return RobotPose(x=target_x, y=target_y, z=target_z, qw=qw, qx=qx, qy=qy, qz=qz)

    def compute_place_target(self, vm_obj: VisionObject, robot_pose: RobotPose) -> RobotPose:
        """计算放置目标位姿。放置时保持拍照位姿态（托盘方向固定）。"""
        target_x = (
            robot_pose.x
            + vm_obj.x / 1000.0
            + self._config.camera_to_suction_dx
            + self._config.compensation_dx
        )
        target_y = (
            robot_pose.y
            + vm_obj.y / 1000.0
            + self._config.camera_to_suction_dy
            + self._config.compensation_dy
        )
        target_z = self._config.work_z

        return RobotPose(
            x=target_x, y=target_y, z=target_z,
            qw=robot_pose.qw, qx=robot_pose.qx,
            qy=robot_pose.qy, qz=robot_pose.qz,
        )

    def camera_to_robot(self, x_mm: float, y_mm: float, robot_pose: RobotPose) -> tuple[float, float, float]:
        """将相机坐标转为机器人基坐标 (x_m, y_m, z_m)。供 VisionObject.to_robot_coords 调用。"""
        rx = robot_pose.x + x_mm / 1000.0 + self._config.camera_to_suction_dx + self._config.compensation_dx
        ry = robot_pose.y + y_mm / 1000.0 + self._config.camera_to_suction_dy + self._config.compensation_dy
        return (rx, ry, self._config.work_z)


def average_detections(detections: list[VisionObject]) -> tuple[float, float, float]:
    """多次检测结果取平均，减少单次误差。返回 (avg_x_mm, avg_y_mm, avg_angle_deg)。"""
    if not detections:
        return (0.0, 0.0, 0.0)
    n = len(detections)
    avg_x = sum(d.x for d in detections) / n
    avg_y = sum(d.y for d in detections) / n
    avg_angle = sum(d.angle for d in detections) / n
    return (avg_x, avg_y, avg_angle)
