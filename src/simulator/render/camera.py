# SPDX-License-Identifier: Apache-2.0
"""腕部虚拟相机：针孔内参 + 法兰安装外参（issue #404；六参数安装几何见 ADR 0018）。

- 内参：分辨率 3072×2048（对齐真机 VM 出图，issue #640）、水平视场角 60°
  （真机 HFOV 未实测、暂按 60° 假设，实测后两处同改），换算焦距
  fx=fy≈2660.4px（正方形像素），主点取图像中心；全部为命名常量可配。
  焦距与 agent 侧 AppConfig.camera_focal_px 默认值成对——改一处必须同步另一处。
- 外参：相机刚性绑定法兰肩部（不吃弹簧压缩）。光心 = 法兰位置 +
  R_flange·(dx, dy, dz)——位置偏移不含安装姿态角（安装点是法兰上的刚体点）；
  相机姿态 = 法兰姿态 ∘ 安装姿态角 R(rx, ry, rz)（RPY Z-Y-X 序；rx/ry 为光轴
  小倾角，rz 为绕法兰安装轴的物理安装转角、全角度合法，issue #533）。
- 无姿态角时相机系即法兰系：法兰朝下工作姿态 (0,1,0,0) 时 Z_cam（光轴）指向基系
  -Z（朝桌面），图像 u 轴对应基系 +X、v 轴对应基系 -Y。图像坐标系约定见
  docs/design/coordinate-system.md §2：原点左上，u 右 v 下。
- 镜头畸变（issue #504）：OpenCV 惯例五系数（k1/k2/k3 径向 + p1/p2 切向，次序
  (k1,k2,p1,p2,k3)），默认全 0 = 无畸变（对齐真机链路默认等效零畸变口径，
  vision issue #142 / #670 可辨识性闸）。畸变数学只在归一化坐标域应用
  （project_camera），WebGL 渲染侧经 #795 的 GLSL 后处理按**同一公式**逐像素
  应用（scene/distortion.js，webgl 语义测试对拍锁定——一份模型两处实现，测试
  保证不漂移）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from robot_protocol.pose import quaternion_multiply, quaternion_to_rotation_matrix, rotate_vector, rpy_to_quaternion
from simulator.world.entities import ToolHead

# 分辨率（px）：对齐真机 VM 出图 3072×2048（issue #640，tests/embodied_agent/data
# 真机照片 56/56 张实测该分辨率）
CAMERA_WIDTH = 3072
CAMERA_HEIGHT = 2048
# 水平视场角（度）：fx = fy = (W/2) / tan(fov/2) ≈ 2660.4px；真机 HFOV 未实测暂按 60°
CAMERA_HORIZONTAL_FOV_DEG = 60.0
# 近裁剪面（米）：面片角点进入该距离内时逐角裁剪多边形（Sutherland–Hodgman，
# issue #499），只裁去过近部分防投影发散；整面过近才整面丢弃
NEAR_PLANE_M = 0.01
# 镜头畸变系数（OpenCV 惯例次序 k1,k2,p1,p2,k3；默认无畸变，对齐真机链路不纠
# 畸变的现状，vision issue #142）
NO_DISTORTION: tuple[float, float, float, float, float] = (0.0, 0.0, 0.0, 0.0, 0.0)


def validate_distortion(coeffs: tuple[float, ...] | list[float]) -> tuple[float, float, float, float, float]:
    """畸变五系数校验与规范化（全仓库唯一校验点，#795 评审收敛）。

    长度必须为 5（k1,k2,p1,p2,k3，OpenCV 惯例次序），返回 float 五元组；
    长度不符抛 ValueError（参数编程错误，不静默截断/补零）。
    """
    if len(coeffs) != 5:
        raise ValueError(f"畸变系数必须为 5 个（k1,k2,p1,p2,k3），得到 {len(coeffs)} 个")
    k1, k2, p1, p2, k3 = (float(c) for c in coeffs)
    return (k1, k2, p1, p2, k3)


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
        distortion: tuple[float, float, float, float, float] | None = None,
    ) -> None:
        self.width = width
        self.height = height
        self.fx = (width / 2.0) / math.tan(math.radians(horizontal_fov_deg) / 2.0)
        self.fy = self.fx
        self.cx = width / 2.0
        self.cy = height / 2.0
        self.near_plane = near_plane
        if distortion is None:
            self.distortion = NO_DISTORTION
        else:
            self.distortion = validate_distortion(distortion)

    def view_from_toolhead(self, toolhead: ToolHead) -> CameraView:
        """由法兰位姿 + 相机安装参数解算当前帧外参（相机刚性绑定法兰，不吃弹簧压缩）。

        光心位置偏移经 R_flange 旋转（安装点是法兰刚体上的点，不含安装姿态角）；
        相机姿态 = 法兰姿态 ∘ 安装姿态角 (rx, ry, rz)（四元数合成经 robot_protocol
        协议原语；rz 为绕法兰安装轴的物理安装转角，全角度合法，issue #533）。
        """
        flange = toolhead.flange
        flange_q = (flange.qw, flange.qx, flange.qy, flange.qz)
        tilt_q = rpy_to_quaternion(toolhead.camera_rx, toolhead.camera_ry, toolhead.camera_rz)
        rotation = quaternion_to_rotation_matrix(*quaternion_multiply(flange_q, tilt_q))
        offset = rotate_vector(flange_q, (toolhead.camera_dx, toolhead.camera_dy, toolhead.camera_dz))
        center = (flange.x + offset[0], flange.y + offset[1], flange.z + offset[2])
        return CameraView(center=center, rotation=rotation)

    def to_camera(self, view: CameraView, point: tuple[float, float, float]) -> tuple[float, float, float]:
        """基坐标系点 → 相机系坐标（米）。"""
        p = view.rotation.T @ (np.asarray(point, dtype=np.float64) - np.asarray(view.center, dtype=np.float64))
        return (float(p[0]), float(p[1]), float(p[2]))

    def project_camera(self, x: float, y: float, z: float) -> tuple[float, float]:
        """相机系点 → 像素 (u, v)，含镜头畸变（归一化坐标域，OpenCV 惯例）。

        前置条件：z ≥ near_plane 由调用方保证（renderer 近裁剪后调用、project
        判定后调用，不重复判定——禁止过度兜底）。默认零畸变时退化为线性
        fx·x/z+cx, fy·y/z+cy。
        """
        k1, k2, p1, p2, k3 = self.distortion
        xn, yn = x / z, y / z
        r2 = xn * xn + yn * yn
        radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2
        xd = xn * radial + 2.0 * p1 * xn * yn + p2 * (r2 + 2.0 * xn * xn)
        yd = yn * radial + p1 * (r2 + 2.0 * yn * yn) + 2.0 * p2 * xn * yn
        return (self.fx * xd + self.cx, self.fy * yd + self.cy)

    def project(self, view: CameraView, point: tuple[float, float, float]) -> tuple[float, float] | None:
        """基坐标系点 → 像素 (u, v)；点在近裁剪面之后（不可见）返回 None。"""
        x, y, z = self.to_camera(view, point)
        if z < self.near_plane:
            return None
        return self.project_camera(x, y, z)
