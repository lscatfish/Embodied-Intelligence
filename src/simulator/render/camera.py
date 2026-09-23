# SPDX-License-Identifier: Apache-2.0
"""腕部虚拟相机：针孔内参 + 法兰安装外参（issue #404；六参数安装几何见 ADR 0018）。

- 内参：分辨率 3072×2048（对齐真机 VM 出图，issue #640）、水平视场角
  47.896°（实机实测口径，#1904：camera_model.json estimated_focal_px=
  3458.36px 反推），换算焦距 fx=fy≈3458.4px（正方形像素），主点取图像
  中心；全部为命名常量可配。
  `frame_from_world_snapshot` 自 #1413 起支持帧级 `fov_deg` 覆盖（面板视场角
  旋钮，40~80° 校验在 config/mount.validate_camera_fov），覆盖时经
  `fx_from_fov`（全仓库唯一 fx 换算实现，构造期同源）重算本帧内参；缺省与构造期内参一致。焦距与 agent 侧 AppConfig.camera_focal_px 默认值成对
  （#1408 真机标定治本前）。
- 外参：相机刚性绑定法兰肩部（不吃弹簧压缩）。光心 = 法兰位置 +
  R_flange·(dx, dy, dz)——位置偏移不含安装姿态角（安装点是法兰刚体上的点）；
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
  保证不漂移）。CAPTURE 渲染链路的畸变运行态唯一持有者是 RenderState
  （#923/ADR 0025），相机实例自带的 distortion 仅供投影数学消费。
- CameraFrame（#923）：`frame_from_world_snapshot` 从世界渲染快照的冻结工具头
  值生成一帧相机参数（内参直传 + view_matrix + native 所需 eye/u/v/w），
  外参数学与 view_from_toolhead 同一实现（`_view_from_parts`，禁止复制公式）；
  view matrix 组装的唯一实现 `view_matrix_from_camera_view` 在本模块
  （原 webgl/protocol.py 迁入，#923 收敛：全仓库一处矩阵组装）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from robot_protocol.pose import (
    RobotPose,
    quaternion_multiply,
    quaternion_to_rotation_matrix,
    rotate_vector,
    rpy_to_quaternion,
)
from simulator.render.snapshot import CameraFrame, WorldRenderSnapshot
from simulator.world.entities import ToolHead

# 分辨率（px）：对齐真机 VM 出图 3072×2048（issue #640，tests/embodied_agent/data
# 真机照片 56/56 张实测该分辨率）
CAMERA_WIDTH = 3072
CAMERA_HEIGHT = 2048
# 水平视场角（度）：实机实测口径（#1904）——runtime_config/calibration/camera_model.json
# intrinsics_estimate.estimated_focal_px = 3458.3603824982224px（2026-09 实机标定），
# HFOV = 2·atan((W/2)/fx) = 47.895948124067424°；fx = fy = (W/2) / tan(fov/2) ≈ 3458.4px。
# 实机重标定焦距变化时同步更新本值（换算公式同上）
CAMERA_HORIZONTAL_FOV_DEG = 47.895948124067424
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


def fx_from_fov(width: float, fov_deg: float) -> float:
    """水平视场角 → 焦距 fx 换算**唯一实现**（正方形像素：fx = (W/2) / tan(fov/2)）。

    构造期（`VirtualCamera.__init__`）与帧级覆盖
    （`frame_from_world_snapshot(fov_deg=...)`，#1413）共用本函数——保证「默认
    60° 时快照 fx 恒等于构造期内参」的位级一致不会因公式演进而静默漂移；值域
    校验不在此（唯一校验点 = config/mount.validate_camera_fov）。
    """
    return (width / 2.0) / math.tan(math.radians(fov_deg) / 2.0)


@dataclass(frozen=True)
class CameraView:
    """一帧的相机外参快照（基坐标系）。"""

    center: tuple[float, float, float]  # 光心（基坐标系，米）
    rotation: np.ndarray  # 3×3，基系向量 = rotation @ 相机系向量


def view_matrix_from_camera_view(view: CameraView) -> list[float]:
    """CameraView → 4×4 列主序 view matrix（world→camera，OpenGL 约定）。

    CameraView.rotation 语义为「基系向量 = rotation @ 相机系向量」（本模块）：
    相机系 z 轴沿**光轴方向**（朝下相机 +z_cam 指基系 -Z）。而 three/WebGL 相机
    视线沿自身 **-Z**。若直接取 rotation 转置作为 view matrix，出图页相机视线会
    反转（视前方点 z 变正被近裁剪面剔除，场景不可见）。因此需把相机绕 x_cam 轴
    翻转 180°（R_T = R_C · Rx(π)，y/z 轴同时反转，det=+1 仍为刚体旋转）——该翻转
    同时使投影像素 v 方向与 project_camera 完全一致（渲染与投影同源，
    webgl 语义测试锁定）。旋转部分取 R_T 的转置（基系→相机系），平移 =
    -R_T^T·center。列主序 16 元数组，与 three.Matrix4.fromArray 一致（JS 侧直设
    camera.matrixWorldInverse）。

    全仓库唯一实现（#923：自 webgl/protocol.py 迁入；CameraFrame 与 webgl 测试
    共用，不得出现第二份矩阵组装）。
    """
    # 相机系→基系；视线沿 +z_cam → three 相机视线沿 -z_T，绕 x_cam 翻转 π 对齐
    rot = view.rotation @ np.diag([1.0, -1.0, -1.0])
    rot_t = rot.T
    t = -(rot_t @ np.asarray(view.center, dtype=np.float64))
    return [
        float(rot_t[0, 0]),
        float(rot_t[1, 0]),
        float(rot_t[2, 0]),
        0.0,
        float(rot_t[0, 1]),
        float(rot_t[1, 1]),
        float(rot_t[2, 1]),
        0.0,
        float(rot_t[0, 2]),
        float(rot_t[1, 2]),
        float(rot_t[2, 2]),
        0.0,
        float(t[0]),
        float(t[1]),
        float(t[2]),
        1.0,
    ]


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
        # 构造期 FOV 与 fx 都经 fx_from_fov 唯一实现（帧级覆盖同源，禁止第二处公式）
        self._horizontal_fov_deg = horizontal_fov_deg
        self.fx = fx_from_fov(width, horizontal_fov_deg)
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

        外参公式唯一实现在 `_view_from_parts`（#923：世界渲染快照路径
        `frame_from_world_snapshot` 委托同一数学，禁止复制公式）。
        """
        return _view_from_parts(
            toolhead.flange,
            (toolhead.camera_dx, toolhead.camera_dy, toolhead.camera_dz),
            (toolhead.camera_rx, toolhead.camera_ry, toolhead.camera_rz),
        )

    def frame_from_world_snapshot(self, snapshot: WorldRenderSnapshot, fov_deg: float | None = None) -> CameraFrame:
        """从世界渲染快照的冻结工具头值生成一帧相机参数（#923/ADR 0025）。

        外参 = `view_from_toolhead` 同一数学（_view_from_parts 唯一实现）；输出
        CameraFrame（内参直传 + view_matrix（view_matrix_from_camera_view 组装，
        全仓库唯一矩阵实现）+ eye/u/v/w 基向量——OptiX native 光线生成所需，
        WebGL 只消费 view_matrix）。分辨率/主点为相机实例构造期确定值。

        `fov_deg` 为 #1413 的帧级视场角覆盖（面板可调，物理变焦语义）：None 用
        构造期 FOV（60° 默认）；传入时按 `fx_from_fov(width, fov_deg)` 重算本帧
        fx/fy（主点仍图像中心），WebGL/OptiX 双端消费同一 CameraFrame 零改动。
        本方法是纯数学，不重复校验值域——校验唯一实现在
        `config/mount.validate_camera_fov`（RenderState 构造/切换时把关）。
        """
        toolhead = snapshot.toolhead
        view = _view_from_parts(toolhead.flange, toolhead.camera[:3], toolhead.camera[3:])
        eye = view.center
        # 相机系三轴在基系的表示：rotation 语义「基系向量 = rotation @ 相机系向量」
        # → 各轴基向量 = rotation 对应列。u/v 为像素行/列方向、w 沿光轴（+z_cam）。
        u = (float(view.rotation[0, 0]), float(view.rotation[1, 0]), float(view.rotation[2, 0]))
        v = (float(view.rotation[0, 1]), float(view.rotation[1, 1]), float(view.rotation[2, 1]))
        w = (float(view.rotation[0, 2]), float(view.rotation[1, 2]), float(view.rotation[2, 2]))
        if fov_deg is None:
            fov_deg = self._horizontal_fov_deg
        fx = fx_from_fov(self.width, fov_deg)
        fy = fx
        return CameraFrame(
            width=self.width,
            height=self.height,
            fx=fx,
            fy=fy,
            cx=self.cx,
            cy=self.cy,
            view_matrix=tuple(view_matrix_from_camera_view(view)),
            eye=(float(eye[0]), float(eye[1]), float(eye[2])),
            u=u,
            v=v,
            w=w,
        )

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


def _view_from_parts(
    flange: RobotPose,
    offset: tuple[float, float, float],
    tilt: tuple[float, float, float],
) -> CameraView:
    """外参公式唯一实现（#923）：法兰位姿 + 安装偏移/姿态角 → CameraView。

    光心位置偏移经 R_flange 旋转（安装点是法兰刚体上的点，不含安装姿态角）；
    相机姿态 = 法兰姿态 ∘ 安装姿态角 R(rx, ry, rz)（四元数合成经 robot_protocol
    协议原语；rz 为绕法兰安装轴的物理安装转角，全角度合法，issue #533）。
    view_from_toolhead（ToolHead 实体）与 frame_from_world_snapshot（冻结快照）
    都委托本函数——同一数学不得复制第二份。
    """
    flange_q = (flange.qw, flange.qx, flange.qy, flange.qz)
    tilt_q = rpy_to_quaternion(tilt[0], tilt[1], tilt[2])
    rotation = quaternion_to_rotation_matrix(*quaternion_multiply(flange_q, tilt_q))
    moved = rotate_vector(flange_q, offset)
    center = (flange.x + moved[0], flange.y + moved[1], flange.z + moved[2])
    return CameraView(center=center, rotation=rotation)
