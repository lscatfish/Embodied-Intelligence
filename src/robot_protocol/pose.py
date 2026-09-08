# SPDX-License-Identifier: Apache-2.0
"""机器人末端位姿值类型与姿态数学原语（四元数/向量旋转），Agent 与 Simulator 共用。

本模块是中立协议底座 `robot_protocol` 的一部分（ADR 0017）：承载线路协议原语——
位姿值类型 `RobotPose`（含线路序列化与持久化 dict 形态）与四元数/RPY 数学原语。
RPY/坐标约定对齐 docs/design/coordinate-system.md（Z-Y-X，基坐标系，单位米）。

任务域概念（PickTarget、框角折叠/圆平均等方块域数学）不属于协议原语，留在
`embodied_agent/robot/placement/math.py`，不进入本模块。
"""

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

    def __log_summary__(self) -> str:
        """日志摘要：坐标+四元数完整（issue #268 位姿角度信息的唯一无歧义载体，不得截断）。"""
        return f"({self.x:.4f},{self.y:.4f},{self.z:.4f} q={self.qw:.4f},{self.qx:.4f},{self.qy:.4f},{self.qz:.4f})"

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


def quaternion_to_rotation_matrix(qw: float, qx: float, qy: float, qz: float) -> np.ndarray:
    """单位四元数 (qw, qx, qy, qz) → 3×3 旋转矩阵（基系向量 = R @ 局部系向量）。

    姿态数学原语（ADR 0017 中立底座）：simulator 世界层/渲染层与后续消费方共用的
    公共实现；输入须为单位四元数——RobotPose 的协议真值（非单位输入先 normalize_quaternion）。
    calibration 模块私有的 _rotation_matrix 副本暂不合并（agent 侧代码，后续统一）。
    """
    return np.array(
        [
            [1.0 - 2.0 * (qy * qy + qz * qz), 2.0 * (qx * qy - qw * qz), 2.0 * (qx * qz + qw * qy)],
            [2.0 * (qx * qy + qw * qz), 1.0 - 2.0 * (qx * qx + qz * qz), 2.0 * (qy * qz - qw * qx)],
            [2.0 * (qx * qz - qw * qy), 2.0 * (qy * qz + qw * qx), 1.0 - 2.0 * (qx * qx + qy * qy)],
        ],
        dtype=np.float64,
    )
