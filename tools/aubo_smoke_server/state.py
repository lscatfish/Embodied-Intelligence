"""ArmState：模拟机械臂状态（位姿 + IO + 四元数运算 + IK 检查）。"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

ARM_REACH = 0.924  # AUBO-i5 臂展（米）

DEFAULT_POSE = (0.3, -0.2, 0.15, 1.0, 0.0, 0.0, 0.0)


def quaternion_to_rpy(qw: float, qx: float, qy: float, qz: float) -> tuple[float, float, float]:
    """四元数 → RPY（roll, pitch, yaw），弧度。"""
    sinr_cosp = 2.0 * (qw * qx + qy * qz)
    cosr_cosp = 1.0 - 2.0 * (qx * qx + qy * qy)
    roll = math.atan2(sinr_cosp, cosr_cosp)

    sinp = 2.0 * (qw * qy - qz * qx)
    sinp = max(-1.0, min(1.0, sinp))
    pitch = math.asin(sinp)

    siny_cosp = 2.0 * (qw * qz + qx * qy)
    cosy_cosp = 1.0 - 2.0 * (qy * qy + qz * qz)
    yaw = math.atan2(siny_cosp, cosy_cosp)

    return roll, pitch, yaw


def rpy_to_quaternion(roll: float, pitch: float, yaw: float) -> tuple[float, float, float, float]:
    """RPY（弧度）→ 四元数 (qw, qx, qy, qz)。"""
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)

    qw = cr * cp * cy + sr * sp * sy
    qx = sr * cp * cy - cr * sp * sy
    qy = cr * sp * cy + sr * cp * sy
    qz = cr * cp * sy - sr * sp * cy
    return qw, qx, qy, qz


def check_ik(x: float, y: float, z: float) -> bool:
    """简化 IK 检查：目标点到基座距离是否超出臂展。"""
    return math.sqrt(x * x + y * y + z * z) <= ARM_REACH


@dataclass
class ArmState:
    """机械臂完整状态。"""

    pose: list[float] = field(default_factory=lambda: list(DEFAULT_POSE))
    home: list[float] = field(default_factory=lambda: list(DEFAULT_POSE))
    suction: bool = False
    light: bool = False
    speed: float = 0.10
    speed_gear: str = "MEDIUM"
    connection_count: int = 0
    # 指令环形日志（回放比对用：断言业务实际发出了什么指令序列）
    command_log: deque = field(default_factory=lambda: deque(maxlen=1000))

    # 动态配置（Web 可调）
    error_cmd: str | None = None
    latency: float = 0.0

    @property
    def x(self) -> float:
        return self.pose[0]

    @property
    def y(self) -> float:
        return self.pose[1]

    @property
    def z(self) -> float:
        return self.pose[2]

    def format_pose(self) -> str:
        return "POSE," + ",".join(f"{v:.6f}" for v in self.pose)

    def set_pose(self, x: float, y: float, z: float, qw: float, qx: float, qy: float, qz: float) -> None:
        self.pose = [x, y, z, qw, qx, qy, qz]

    def translate(self, dx: float, dy: float, dz: float) -> None:
        self.pose[0] += dx
        self.pose[1] += dy
        self.pose[2] += dz

    def rotate_rel(self, droll: float, dpitch: float, dyaw: float) -> None:
        qw, qx, qy, qz = self.pose[3], self.pose[4], self.pose[5], self.pose[6]
        roll, pitch, yaw = quaternion_to_rpy(qw, qx, qy, qz)
        nqw, nqx, nqy, nqz = rpy_to_quaternion(roll + droll, pitch + dpitch, yaw + dyaw)
        self.pose[3] = nqw
        self.pose[4] = nqx
        self.pose[5] = nqy
        self.pose[6] = nqz

    def go_home(self) -> None:
        self.pose = list(self.home)
