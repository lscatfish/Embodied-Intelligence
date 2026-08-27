# SPDX-License-Identifier: Apache-2.0
"""放置校正栈施加数学：刚体校正、世界系补偿与工具推压换算（ADR 0013，issue #679）。

ADR 0013 裁决补偿栈归属：经验**估计**在 calibration（样本、估计器、持久化），
施加**数学**是纯函数，原属 calibration/placement.py（`RigidCorrection`/
`apply_correction`）与 calibration/compensation.py（`apply_world_compensation`/
`ToolPushCorrection`），因 robot 侧放置合成 3 处消费构成 robot→calibration
反向依赖，按依赖方向规则（规范 §6）下沉到底座。纯数学（仅依赖 math 与
robot_protocol.pose，ADR 0017）；calibration 两个原模块自本模块派生再导出。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from robot_protocol.pose import (
    RobotPose,
    normalize_quaternion,
    quaternion_angle_deg,
    quaternion_multiply,
    rotate_vector,
)

IDENTITY_QUATERNION = (1.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True)
class RigidCorrection:
    """法兰局部坐标系中的刚体修正，平移单位为米。"""

    translation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    quaternion: tuple[float, float, float, float] = IDENTITY_QUATERNION

    def __post_init__(self) -> None:
        translation = tuple(float(value) for value in self.translation)
        if len(translation) != 3 or not all(math.isfinite(value) for value in translation):
            raise ValueError("平移必须是三个有限数")
        object.__setattr__(self, "translation", translation)
        object.__setattr__(self, "quaternion", normalize_quaternion(self.quaternion))

    @property
    def distance_m(self) -> float:
        return math.sqrt(sum(value * value for value in self.translation))

    @property
    def angle_deg(self) -> float:
        return quaternion_angle_deg(self.quaternion, IDENTITY_QUATERNION)


def apply_correction(raw: RobotPose, correction: RigidCorrection) -> RobotPose:
    """计算 ``T_final = T_raw * ΔT``。"""
    rotated = rotate_vector(raw.quaternion, correction.translation)
    quaternion = quaternion_multiply(raw.quaternion, correction.quaternion)
    return RobotPose(
        x=raw.x + rotated[0],
        y=raw.y + rotated[1],
        z=raw.z + rotated[2],
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


def rotate_xy_deg(x: float, y: float, rotation_deg: float) -> tuple[float, float]:
    """世界系二维点绕原点旋转（度，逆时针正）。板位姿跟随的唯一旋转原语（issue #273）。"""
    theta = math.radians(rotation_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    return (x * cos_t - y * sin_t, x * sin_t + y * cos_t)


def yaw_quaternion(yaw_rad: float) -> tuple[float, float, float, float]:
    """绕世界 z 的 yaw 旋转四元数（原 calibration/compensation.py 的 _yaw_quaternion）。"""
    half = yaw_rad / 2.0
    return (math.cos(half), 0.0, 0.0, math.sin(half))


@dataclass(frozen=True)
class PlaceHeadingFrame:
    """最终放置工具 X 轴的世界系水平朝向，用于工具推压补偿二维换系。"""

    heading_rad: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.heading_rad):
            raise ValueError("放置朝向必须是有限弧度值")

    @classmethod
    def from_quaternion(cls, quaternion: tuple[float, float, float, float]) -> PlaceHeadingFrame:
        """从完整法兰姿态的工具 X 轴水平投影计算实际放置朝向。"""
        tool_x_world = rotate_vector(quaternion, (1.0, 0.0, 0.0))
        horizontal_norm = math.hypot(tool_x_world[0], tool_x_world[1])
        if horizontal_norm <= 1e-9:
            raise ValueError("工具 X 轴没有稳定的水平投影")
        return cls(math.atan2(tool_x_world[1], tool_x_world[0]))

    def world_to_heading(self, vector: tuple[float, float]) -> tuple[float, float]:
        """把世界系 XY 向量反旋到放置朝向系（forward/left）。"""
        return rotate_xy_deg(vector[0], vector[1], -math.degrees(self.heading_rad))

    def heading_to_world(self, vector: tuple[float, float]) -> tuple[float, float]:
        """把放置朝向系（forward/left）向量旋到世界系 XY。"""
        return rotate_xy_deg(vector[0], vector[1], math.degrees(self.heading_rad))


@dataclass(frozen=True)
class ToolPushCorrection:
    """放置朝向系中的工具推压 XY 补偿，单位为米。"""

    forward_m: float = 0.0
    left_m: float = 0.0

    def __post_init__(self) -> None:
        if not all(math.isfinite(value) for value in (self.forward_m, self.left_m)):
            raise ValueError("工具推压补偿必须是有限数")

    def magnitude_m(self) -> float:
        return math.hypot(self.forward_m, self.left_m)

    def to_world_xy(self, quaternion: tuple[float, float, float, float]) -> tuple[float, float]:
        """按最终法兰工具 X 水平朝向转换为世界系 XY。"""
        frame = PlaceHeadingFrame.from_quaternion(quaternion)
        return frame.heading_to_world((self.forward_m, self.left_m))

    def plus_scaled(self, increment: ToolPushCorrection, scale: float) -> ToolPushCorrection:
        """返回当前补偿追加缩放增量后的新值。"""
        return ToolPushCorrection(
            forward_m=self.forward_m + scale * increment.forward_m,
            left_m=self.left_m + scale * increment.left_m,
        )

    def to_dict(self) -> dict[str, float]:
        return {"forward_m": self.forward_m, "left_m": self.left_m}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolPushCorrection:
        return cls(forward_m=float(data["forward_m"]), left_m=float(data["left_m"]))


def apply_world_compensation(pose: RobotPose, *, dx_m: float, dy_m: float, yaw_deg: float) -> RobotPose:
    """世界系补偿直接施加到放置位姿（issue #272）：与视觉复检测量同系施加。

    - 平移：位置直接加 (dx, dy, 0)（视觉测的是世界系偏差，无需帧变换）；
    - yaw：姿态四元数左乘绕世界 z 的旋转，q' = Rz(γ) ⊗ q。
      视觉角度与机器人 yaw 同为世界系逆时针正（robot/placement/math.py PickTarget 契约），
      左乘后施加方向与测量符号一致；Rz(γ)ẑ=ẑ 在世界系同样成立，垂直性校准不被破坏。

    历史教训（issue #272，2026-08-07 上机实锤）：旧实现 derive_compensation 把 yaw 做
    法兰局部最右乘 Rz(γ)（q' = q ⊗ Rz(γ)）——放置姿态下吸盘朝下、法兰 z 与世界 z
    反平行，局部 +γ 等于世界系 −γ，施加方向与测量相反，学习闭环形成正反馈
    （残差被放大而非抵消，yaw 补偿每轮约 −1° 单调发散）。平移未受影响是因为
    旧实现经逆四元数做了正确的帧映射。
    """
    quaternion = quaternion_multiply(yaw_quaternion(math.radians(yaw_deg)), pose.quaternion)
    return RobotPose(
        x=pose.x + dx_m,
        y=pose.y + dy_m,
        z=pose.z,
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )
