"""腕部虚拟相机：针孔内参 + 法兰安装外参（issue #404；五参数安装几何见 ADR 0018）。

- 内参：分辨率 1280×960、水平视场角约 60°，换算焦距 fx=fy≈1108.5px（正方形像素），
  主点取图像中心；全部为命名常量可配。
- 外参：相机刚性绑定法兰肩部（不吃弹簧压缩）。光心 = 法兰位置 +
  R_flange·(dx, dy, dz)——位置偏移不含倾角（安装点是法兰上的刚体点）；
  相机姿态 = 法兰姿态 ∘ 光轴倾角 R(rx, ry)（RPY Z-Y-X 序、yaw=0，小角度）。
- 无倾角时相机系即法兰系：法兰朝下工作姿态 (0,1,0,0) 时 Z_cam（光轴）指向基系
  -Z（朝桌面），图像 u 轴对应基系 +X、v 轴对应基系 -Y。图像坐标系约定见
  docs/design/coordinate-system.md §2：原点左上，u 右 v 下。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from robot_protocol.pose import quaternion_multiply, rotate_vector, rpy_to_quaternion
from simulator.entities import ToolHead

# 分辨率（px）
CAMERA_WIDTH = 1280
CAMERA_HEIGHT = 960
# 水平视场角（度）：fx = fy = (W/2) / tan(fov/2) ≈ 1108.5px
CAMERA_HORIZONTAL_FOV_DEG = 60.0
# 近裁剪面（米）：面片角点进入该距离内时逐角裁剪多边形（Sutherland–Hodgman，
# issue #499），只裁去过近部分防投影发散；整面过近才整面丢弃
NEAR_PLANE_M = 0.01


def quaternion_to_rotation_matrix(qw: float, qx: float, qy: float, qz: float) -> np.ndarray:
    """单位四元数 (qw, qx, qy, qz) → 3×3 旋转矩阵（基系向量 = R @ 局部系向量）。

    注：仓库已有的四元数旋转实现（calibration/placement._rotate_vector、
    calibration/tool_tip._rotation_matrix）均为 calibration 模块私有符号；
    simulator 定位为只依赖 robot_protocol.pose 的基底层，不跨模块 import 私有符号，
    故在此写最小实现（标准公式，输入须为单位四元数——RobotPose 的协议真值）。
    """
    return np.array(
        [
            [1.0 - 2.0 * (qy * qy + qz * qz), 2.0 * (qx * qy - qw * qz), 2.0 * (qx * qz + qw * qy)],
            [2.0 * (qx * qy + qw * qz), 1.0 - 2.0 * (qx * qx + qz * qz), 2.0 * (qy * qz - qw * qx)],
            [2.0 * (qx * qz - qw * qy), 2.0 * (qy * qz + qw * qx), 1.0 - 2.0 * (qx * qx + qy * qy)],
        ],
        dtype=np.float64,
    )


@dataclass(frozen=True)
class CameraView:
    """一帧的相机外参快照（基坐标系）。"""

    center: tuple[float, float, float]  # 光心（基坐标系，米）
    rotation: np.ndarray  # 3×3，基系向量 = rotation @ 相机系向量


class VirtualCamera:
    """腕部针孔相机。内参构造时确定；外参随法兰位姿逐帧解算（view_from_toolhead）。"""

    def __init__(
        self,
        width: int = CAMERA_WIDTH,
        height: int = CAMERA_HEIGHT,
        horizontal_fov_deg: float = CAMERA_HORIZONTAL_FOV_DEG,
        near_plane: float = NEAR_PLANE_M,
    ) -> None:
        self.width = width
        self.height = height
        self.fx = (width / 2.0) / math.tan(math.radians(horizontal_fov_deg) / 2.0)
        self.fy = self.fx
        self.cx = width / 2.0
        self.cy = height / 2.0
        self.near_plane = near_plane

    def view_from_toolhead(self, toolhead: ToolHead) -> CameraView:
        """由法兰位姿 + 相机安装参数解算当前帧外参（相机刚性绑定法兰，不吃弹簧压缩）。

        光心位置偏移经 R_flange 旋转（安装点是法兰刚体上的点，不含光轴倾角）；
        相机姿态 = 法兰姿态 ∘ 倾角（四元数合成经 robot_protocol 协议原语）。
        """
        flange = toolhead.flange
        flange_q = (flange.qw, flange.qx, flange.qy, flange.qz)
        tilt_q = rpy_to_quaternion(toolhead.camera_rx, toolhead.camera_ry, 0.0)
        rotation = quaternion_to_rotation_matrix(*quaternion_multiply(flange_q, tilt_q))
        offset = rotate_vector(flange_q, (toolhead.camera_dx, toolhead.camera_dy, toolhead.camera_dz))
        center = (flange.x + offset[0], flange.y + offset[1], flange.z + offset[2])
        return CameraView(center=center, rotation=rotation)

    def to_camera(self, view: CameraView, point: tuple[float, float, float]) -> tuple[float, float, float]:
        """基坐标系点 → 相机系坐标（米）。"""
        p = view.rotation.T @ (np.asarray(point, dtype=np.float64) - np.asarray(view.center, dtype=np.float64))
        return (float(p[0]), float(p[1]), float(p[2]))

    def project(self, view: CameraView, point: tuple[float, float, float]) -> tuple[float, float] | None:
        """基坐标系点 → 像素 (u, v)；点在近裁剪面之后（不可见）返回 None。"""
        x, y, z = self.to_camera(view, point)
        if z < self.near_plane:
            return None
        return (self.fx * x / z + self.cx, self.fy * y / z + self.cy)
