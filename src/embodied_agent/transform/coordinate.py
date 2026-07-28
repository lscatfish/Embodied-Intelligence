"""坐标解算：相机坐标 → 机器人基坐标 + 固定偏移补偿。"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose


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

    # ─── 坐标解算 ───

    def camera_to_robot(self, x_mm: float, y_mm: float, robot_pose: RobotPose) -> tuple[float, float, float]:
        """将相机坐标转为机器人基坐标 (x_m, y_m, z_m)。VM 检测适配器据此解算绝对坐标。"""
        rx = robot_pose.x + x_mm / 1000.0 + self._config.camera_to_suction_dx + self._offset["dx"]
        ry = robot_pose.y + y_mm / 1000.0 + self._config.camera_to_suction_dy + self._offset["dy"]
        return (rx, ry, self._config.work_z + self._offset["dz"])
