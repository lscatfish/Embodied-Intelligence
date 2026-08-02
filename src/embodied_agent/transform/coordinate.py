"""坐标解算：相机坐标 → 吸盘机器人基坐标。"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose


class CoordinateTransform:
    """坐标解算：VM 相机坐标 → 吸盘机器人基坐标。

    核心公式：
        吸盘目标位置 = 拍照时机器人位姿 + VM偏移(mm→m) + N 点标定的相机→吸盘平移
        Z 轴 = 固定工作高度
    """

    def __init__(self, config: AppConfig):
        self._config = config

    # ─── 坐标解算 ───

    def camera_to_robot(self, x_mm: float, y_mm: float, robot_pose: RobotPose) -> tuple[float, float, float]:
        """将相机坐标转为机器人基坐标 (x_m, y_m, z_m)。VM 检测适配器据此解算绝对坐标。"""
        rx = robot_pose.x + x_mm / 1000.0 + self._config.camera_to_suction_dx
        ry = robot_pose.y + y_mm / 1000.0 + self._config.camera_to_suction_dy
        return (rx, ry, self._config.work_z)
