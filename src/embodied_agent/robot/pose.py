"""机器人末端位姿数据类。"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class RobotPose:
    """机器人末端位姿（Base 坐标系）。位置单位：米，姿态：四元数。"""

    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    qw: float = 1.0
    qx: float = 0.0
    qy: float = 0.0
    qz: float = 0.0

    @property
    def quaternion(self) -> tuple[float, float, float, float]:
        """按机器人协议顺序返回姿态真值 ``(qw, qx, qy, qz)``。"""
        return (self.qw, self.qx, self.qy, self.qz)

    def to_command_args(self) -> str:
        """转为命令参数字符串：x,y,z,qw,qx,qy,qz"""
        return f"{self.x},{self.y},{self.z},{self.qw},{self.qx},{self.qy},{self.qz}"

    @property
    def rx(self) -> float:
        """从四元数提取 Roll (rad)。"""
        sinr = 2.0 * (self.qw * self.qx + self.qy * self.qz)
        cosr = 1.0 - 2.0 * (self.qx * self.qx + self.qy * self.qy)
        return math.atan2(sinr, cosr)

    @property
    def ry(self) -> float:
        """从四元数提取 Pitch (rad)。"""
        sinp = 2.0 * (self.qw * self.qy - self.qz * self.qx)
        if abs(sinp) >= 1.0:
            return math.copysign(math.pi / 2, sinp)
        return math.asin(sinp)

    @property
    def rz(self) -> float:
        """从四元数提取 Yaw (rad)。"""
        siny = 2.0 * (self.qw * self.qz + self.qx * self.qy)
        cosy = 1.0 - 2.0 * (self.qy * self.qy + self.qz * self.qz)
        return math.atan2(siny, cosy)

    @classmethod
    def from_command_string(cls, s: str) -> RobotPose:
        """从 POSE,x,y,z,qw,qx,qy,qz 字符串解析。"""
        fields = s.split(",")
        if len(fields) < 8 or fields[0] != "POSE":
            raise ValueError(f"无效的 POSE 字符串: {s}")
        return cls(
            x=float(fields[1]),
            y=float(fields[2]),
            z=float(fields[3]),
            qw=float(fields[4]),
            qx=float(fields[5]),
            qy=float(fields[6]),
            qz=float(fields[7]),
        )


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
    capture_pose: RobotPose  # 拍照位姿：提供 Rx/Ry 姿态基准（放置时 Rz 亦取其 rz）


def rpy_to_quaternion(roll: float, pitch: float, yaw: float) -> tuple[float, float, float, float]:
    """RPY (rad) → 四元数 (qw, qx, qy, qz)。旋转顺序 Z-Y-X。"""
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    qw = cr * cp * cy + sr * sp * sy
    qx = sr * cp * cy - cr * sp * sy
    qy = cr * sp * cy + sr * cp * sy
    qz = cr * cp * sy - sr * sp * cy
    return (qw, qx, qy, qz)


def nearest_square_alignment_rad(angle_rad: float, reference_rad: float) -> float:
    """正方形 90° 旋转对称下，在 {θ, θ±90°, θ+180°} 中选离 reference 最近的角度（issue #268）。

    四个候选间隔 90° 覆盖整圆，行进旋转恒 ≤45°，消除 >90° 大角度行进的撞击风险；
    等距时保持 θ 不变。物理等价依据：正方形块 90° 对称 + 放置 rz 固定 →
    落点与偏置世界方向与选择无关。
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
