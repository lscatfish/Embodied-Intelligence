"""机器人末端位姿数据类与位姿数学原语（四元数/向量旋转、mod-90 角度折叠与圆平均）。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

# 位姿持久化字段顺序（dict 形态）：x,y,z,qw,qx,qy,qz 全 float() 包装。
# float() 包装是格式的一部分：JSON/repr 输出恒带小数点（1 → 1.0），
# homography 标定层内容指纹对该序列化结果取 SHA-256，逐位漂移即全量层失效（issue #399）。
POSE_DICT_FIELDS = ("x", "y", "z", "qw", "qx", "qy", "qz")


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
        return quaternion_to_rpy(self.quaternion)[0]

    @property
    def ry(self) -> float:
        """从四元数提取 Pitch (rad)。"""
        return quaternion_to_rpy(self.quaternion)[1]

    @property
    def rz(self) -> float:
        """从四元数提取 Yaw (rad)。"""
        return quaternion_to_rpy(self.quaternion)[2]

    def to_dict(self) -> dict[str, float]:
        """持久化 dict 形态（``x,y,z,qw,qx,qy,qz`` 全 ``float()`` 包装）——全库唯一实现地。

        含 ``float()`` 包装是格式的一部分：标定层内容指纹、校正样本与补偿样本落盘
        共用本形态，任何逐位变化都会让存量文件的指纹/字节漂移（issue #399）。
        """
        return {name: float(getattr(self, name)) for name in POSE_DICT_FIELDS}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RobotPose:
        """``to_dict`` 的逆操作：逐字段 ``float()`` 解析，缺键抛 KeyError。"""
        return cls(**{name: float(data[name]) for name in POSE_DICT_FIELDS})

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


def quaternion_to_rpy(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float]:
    """四元数 ``(qw, qx, qy, qz)`` → ``(roll, pitch, yaw)`` (rad)，旋转顺序 Z-Y-X。

    ``RobotPose.rx/ry/rz`` 属性的同源实现；元组四元数（如 ``RigidCorrection.quaternion``）
    免构 ``RobotPose`` 直接换算的唯一入口（issue #399）。
    """
    qw, qx, qy, qz = quaternion
    sinr = 2.0 * (qw * qx + qy * qz)
    cosr = 1.0 - 2.0 * (qx * qx + qy * qy)
    roll = math.atan2(sinr, cosr)
    sinp = 2.0 * (qw * qy - qz * qx)
    pitch = math.copysign(math.pi / 2, sinp) if abs(sinp) >= 1.0 else math.asin(sinp)
    siny = 2.0 * (qw * qz + qx * qy)
    cosy = 1.0 - 2.0 * (qy * qy + qz * qz)
    yaw = math.atan2(siny, cosy)
    return (roll, pitch, yaw)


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


# 框角圆均值可信下限：4θ 映射 resultant 长度低于它 = 样本离散到 90° 对称各分支
_MEAN_ANGLE_MIN_RESULTANT = 0.5


def wrap_yaw_deviation_deg(angle_deg: float) -> float:
    """yaw 偏差折叠到 [-45°, 45°)：正方形 90° 对称下的唯一可观测窗口。"""
    folded = math.fmod(angle_deg + 45.0, 90.0) - 45.0
    if folded < -45.0:
        folded += 90.0
    # 浮点边界保护：贴近 ±45°/0° 的读数直接吸附，避免毛刺在两态间跳
    if abs(folded + 45.0) < 1e-9 or abs(folded - 45.0) < 1e-9:
        return -45.0
    if abs(folded) < 1e-12:
        return 0.0
    return folded


def mean_frame_angle_deg(
    angles: list[float], *, min_resultant: float | None = _MEAN_ANGLE_MIN_RESULTANT
) -> float | None:
    """mod 90 折叠框角的圆均值（4θ 映射，90° 周期）。

    ``min_resultant`` 为可信下限：4θ 向量合成的 resultant 长度低于它 = 样本
    离散到 90° 对称各分支，返回 None（诚实声明不可合成，board_pose 既有行为）；
    传 None 关闭守卫、恒返回 float——适用于无冗余度、无可信度通道的场景
    （如 homography 的两个方向估计合成，见 issue #386）。
    """
    if not angles:
        return None
    sin_sum = sum(math.sin(math.radians(4.0 * angle)) for angle in angles)
    cos_sum = sum(math.cos(math.radians(4.0 * angle)) for angle in angles)
    resultant = math.hypot(sin_sum, cos_sum) / len(angles)
    if min_resultant is not None and resultant < min_resultant:
        return None
    return wrap_yaw_deviation_deg(math.degrees(math.atan2(sin_sum, cos_sum)) / 4.0)


def normalize_quaternion(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """归一化并规范四元数符号，使持久化结果稳定为 ``qw >= 0``。"""
    values = np.asarray(quaternion, dtype=np.float64)
    if values.shape != (4,) or not np.isfinite(values).all():
        raise ValueError("四元数必须是四个有限数")
    norm = float(np.linalg.norm(values))
    if norm <= 1e-12:
        raise ValueError("四元数范数必须大于零")
    values /= norm
    if values[0] < 0.0:
        values = -values
    return tuple(float(value) for value in values)


def quaternion_angle_deg(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> float:
    """返回两个旋转的整体夹角（度），对 ``q/-q`` 不敏感。"""
    q1 = np.asarray(normalize_quaternion(first))
    q2 = np.asarray(normalize_quaternion(second))
    dot = float(np.clip(abs(np.dot(q1, q2)), -1.0, 1.0))
    return math.degrees(2.0 * math.acos(dot))


def quaternion_multiply(
    first: tuple[float, float, float, float], second: tuple[float, float, float, float]
) -> tuple[float, float, float, float]:
    aw, ax, ay, az = first
    bw, bx, by, bz = second
    return normalize_quaternion(
        (
            aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
        )
    )


def quaternion_inverse(quaternion: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    qw, qx, qy, qz = normalize_quaternion(quaternion)
    return normalize_quaternion((qw, -qx, -qy, -qz))


def rotate_vector(
    quaternion: tuple[float, float, float, float], vector: tuple[float, float, float]
) -> tuple[float, float, float]:
    qw, qx, qy, qz = normalize_quaternion(quaternion)
    matrix = np.array(
        [
            [1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qz * qw), 2 * (qx * qz + qy * qw)],
            [2 * (qx * qy + qz * qw), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qx * qw)],
            [2 * (qx * qz - qy * qw), 2 * (qy * qz + qx * qw), 1 - 2 * (qx * qx + qy * qy)],
        ],
        dtype=np.float64,
    )
    result = matrix @ np.asarray(vector, dtype=np.float64)
    return tuple(float(value) for value in result)
