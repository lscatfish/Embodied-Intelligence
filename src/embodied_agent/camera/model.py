# SPDX-License-Identifier: Apache-2.0
"""全局相机模型纯数学：多高度扫点标定 + 畸变自标定 + 任意平面/任意位姿解算。

原属 `vision/opencv/camera_model.py`，相机能力独立成模块时整体迁入（issue
#717：模型数学是 vision 与 calibration 的共同下游，归属两方任一侧都构成
同层交叉，独立成 `embodied_agent/camera` 后双向消费均为合法向下依赖）。

数学内核（issue #568/#590）：拍照朝向锁死时，世界 →（去畸变）像素的单应
H = [h1, h2, h3] 满足——前两列不随相机平移与目标面高度变化；第三列对
「相机抬升量 − 目标面抬高量」（相对距离 t）与相机世界系 XY 平移严格线性：

    h3 = h3_ref + t · w − Δx · h1 − Δy · h2

针孔模型下精确成立（非近似）。多档高度扫点共享 (h1, h2, h3_ref, w) 十二个
结构参数；跨档结构约束正是畸变自标定的信号源——畸变系数解错时，各档自由
拟合的单应不再满足上述结构，重投影残差升高。求解焦距只作归一化初值
（主点取画面中心）；issue #1811 起由结构列自动估计有效像素焦距并输出估计
质量诊断（``estimate_metric_intrinsics`` / ``estimate_calibrated_intrinsics``），
估计通过后模型经 ``renormalize_focal`` 换算到估计焦距（几何逐点不变的等价
重参数化）。

平面高度统一用「接触高度」表达——杯尖触到该平面时的法兰 Z 读数：锚定
触摸直接给出锚定面高度，吸盘竖直偏移在一切差值中自动消去，与抓放指令 z
同帧（语义沿用旧 anchor_z）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import hypot, isfinite, sqrt

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

from robot_protocol.placement_math import canonical_angle_from_corners
from robot_protocol.pose import RobotPose

# 畸变系数个数：k1, k2, p1, p2（k3 固定为 0——平行平面多高度扫点对更高阶
# 畸变的约束弱，解它反而引入病态，#568 拍板只解四系数）
DIST_COUNT = 4

# 结构参数未知量布局（DLT 方程按此顺序展开）：h1(3) h2(3) h3_ref(3) w(3)
_STRUCT_DIM = 12

# 每档最少点对数（工程鲁棒性阈值，公开常量）：结构化 DLT 每档 4 点（一般位置）即
# 可唯一求解，但 4/5 点对噪声敏感、含噪泛化劣化明显——6 点是噪声均化 + 畸变可辨识 +
# 每档一致性检验（cv2.findHomography）冗余所需的保守工程点数，非求解数学下限。扫点
# 会话（calibration/homography）与形状点数校验共用本单点声明（issue #1042：每档点数
# 低于此的形状在该流程不可完成，homography start 拒绝）
MIN_POINTS_PER_TIER = 6


@dataclass(frozen=True)
class SweepTier:
    """一档扫点的观测：该档基准法兰 Z（米）与「像素 ↔ 世界 mm」点对。

    点对由扫点会话按平移恒等式合成（world = F + (P_obs − P_i)），
    flange_z 取该档观察位基准 Z（标准高度 + 抬高量）。
    """

    flange_z: float
    point_pairs: tuple[tuple[tuple[float, float], tuple[float, float]], ...]


@dataclass(frozen=True)
class CameraModelQuality:
    """标定质量指标（自检口径，#590 spec）。"""

    reprojection_error_px: float  # 结构模型正向重投影平均误差（px）
    tier_consistency_px: float  # 各档自由单应相互不一致度（数据自检：第三列不共线/前两列不重合的 px 表现）
    point_count: int
    tier_count: int


def _nelder_mead(
    func, x0: np.ndarray, *, step: float, bounds: np.ndarray, max_iter: int = 500, tol: float = 1e-12
) -> np.ndarray:
    """手写 Nelder-Mead 单纯形优化（不引 scipy；目标平滑、维度 4，足够）。

    bounds: (n,2) 上下界——畸变系数按物理合理范围钳位，防弱信号维 runaway。
    """

    def clamp(value: np.ndarray) -> np.ndarray:
        return np.clip(value, bounds[:, 0], bounds[:, 1])

    n = len(x0)
    simplex = [np.array(x0, dtype=np.float64)]
    for i in range(n):
        vertex = np.array(x0, dtype=np.float64)
        vertex[i] += step
        simplex.append(vertex)
    values = np.array([func(clamp(v)) for v in simplex])
    for _ in range(max_iter):
        order = np.argsort(values)
        simplex = [simplex[j] for j in order]
        values = values[order]
        if np.max(np.abs(simplex[1:] - simplex[0])) < tol and np.max(np.abs(values[1:] - values[0])) < tol:
            break
        centroid = np.mean(simplex[:-1], axis=0)
        reflected = clamp(centroid + (centroid - simplex[-1]))
        f_reflected = func(reflected)
        if f_reflected < values[0]:
            expanded = clamp(centroid + 2.0 * (centroid - simplex[-1]))
            f_expanded = func(expanded)
            if f_expanded < f_reflected:
                simplex[-1], values[-1] = expanded, f_expanded
            else:
                simplex[-1], values[-1] = reflected, f_reflected
        elif f_reflected < values[-2]:
            simplex[-1], values[-1] = reflected, f_reflected
        else:
            contracted = clamp(centroid + 0.5 * (simplex[-1] - centroid))
            f_contracted = func(contracted)
            if f_contracted < values[-1]:
                simplex[-1], values[-1] = contracted, f_contracted
            else:
                for j in range(1, n + 1):
                    simplex[j] = clamp(simplex[0] + 0.5 * (simplex[j] - simplex[0]))
                    values[j] = func(simplex[j])
    return simplex[0]


@dataclass(frozen=True)
class GlobalCameraModel:
    """全局相机模型；不拥有存储身份、指纹与热更新生命周期（store 层职责）。

    属性均为标量 / 列表（序列化零拆装）；矩阵列 (h1, h2, h3_ref, w) 为
    世界 mm → 去畸变像素的单应结构参数，w 单位为「每米相对距离的第三列增量」。
    """

    focal_px: float
    principal_u: float
    principal_v: float
    distortion: tuple[float, float, float, float]
    h1: tuple[float, float, float]
    h2: tuple[float, float, float]
    h3_ref: tuple[float, float, float]
    w: tuple[float, float, float]
    reference_pose: RobotPose  # 标定基准拍照位姿（标准高度档的观察位示教位姿）
    anchor_touch_z: float  # 锚定面接触高度（米，触摸帧平面高度基准）
    quality: CameraModelQuality
    # 世界系偏移校正（issue #1863）：像素→世界出口统一减去它（world_to_pixel 相应
    # 加回，保持互逆）。来源 = 锚定触摸对心误差 e（斜角自检 2×2 精确反解）——修正
    # 相机模型世界原点，从源头消除「视觉测量全带 +e / 抓取偏心 −e」的误差链。
    # 缺省 (0,0) = 未校正；参与 to_dict → 内容指纹（改偏移即触发经验失效链）。
    world_offset_mm: tuple[float, float] = (0.0, 0.0)

    # ─── 内核几何 ───

    @property
    def camera_matrix(self) -> np.ndarray:
        return np.array(
            [[self.focal_px, 0.0, self.principal_u], [0.0, self.focal_px, self.principal_v], [0.0, 0.0, 1.0]],
            dtype=np.float64,
        )

    @property
    def distortion_vector(self) -> np.ndarray:
        return np.array(self.distortion, dtype=np.float64)

    def rectify_pixels(self, pixels: list[tuple[float, float]]) -> np.ndarray:
        """原始像素 → 去畸变像素（undistort，逐点操作的纯几何换算）。"""
        if cv2 is None:
            raise RuntimeError("opencv-python 未安装")
        src = np.array(pixels, dtype=np.float64).reshape(-1, 1, 2)
        rectified = cv2.undistortPoints(src, self.camera_matrix, self.distortion, None, self.camera_matrix)
        return rectified.reshape(-1, 2)

    def columns_for(self, capture_pose: RobotPose, plane_touch_z: float) -> np.ndarray:
        """给定拍照位姿与目标面接触高度，组装世界 mm → 去畸变像素的单应三列。

        Δ 取「拍照 − 标定基准」；t = 法兰抬升 − 平面抬高（米）。
        """
        h1 = np.array(self.h1, dtype=np.float64)
        h2 = np.array(self.h2, dtype=np.float64)
        h3_ref = np.array(self.h3_ref, dtype=np.float64)
        w = np.array(self.w, dtype=np.float64)
        dx_mm = (capture_pose.x - self.reference_pose.x) * 1000.0
        dy_mm = (capture_pose.y - self.reference_pose.y) * 1000.0
        dz = capture_pose.z - self.reference_pose.z
        t = dz - (plane_touch_z - self.anchor_touch_z)
        h3 = h3_ref + t * w - dx_mm * h1 - dy_mm * h2
        return np.column_stack([h1, h2, h3])

    # ─── 运行时解算 ───

    def optical_footprint_xy(self, capture_pose: RobotPose, plane_touch_z: float) -> tuple[float, float]:
        """光轴与指定接触高度平面的交点（世界 mm，issue #670 期 2 归中原语）。

        transform(principal_u, principal_v) 的语义化别名：主点沿光轴落到目标面
        的世界位置——归中观察位即让该点对准目标 xy（motion.optical_centering
        .centered_capture_pose 消费）。主点处径向畸变为零，畸变开关（#670 期 1）
        注入的零畸变等效模型下本值不变。
        """
        return self.transform(
            self.principal_u, self.principal_v, capture_pose=capture_pose, plane_touch_z=plane_touch_z
        )

    def transform(
        self,
        u: float,
        v: float,
        *,
        capture_pose: RobotPose,
        plane_touch_z: float,
    ) -> tuple[float, float]:
        """像素 → 世界坐标 (mm)。先去畸变，再按拍照位姿/目标面高度求交。"""
        return self._intersect_rectified(self.rectify_pixels([(u, v)]), capture_pose, plane_touch_z)[0]

    def transform_points(
        self,
        pixels: list[tuple[float, float]],
        *,
        capture_pose: RobotPose,
        plane_touch_z: float,
    ) -> list[tuple[float, float]]:
        """批量像素 → 世界 mm（一次去畸变，逐点求交）。"""
        if not pixels:
            return []
        return self._intersect_rectified(self.rectify_pixels(pixels), capture_pose, plane_touch_z)

    def _intersect_rectified(
        self,
        rectified: np.ndarray,
        capture_pose: RobotPose,
        plane_touch_z: float,
    ) -> list[tuple[float, float]]:
        """已去畸变像素 → 世界 mm（单点/批量/估高共用，避免重复去畸变）。"""
        return self._intersect_with_matrix(
            self.columns_for(capture_pose, plane_touch_z), rectified, world_offset_xy=self.world_offset_mm
        )

    @staticmethod
    def _intersect_with_matrix(
        matrix: np.ndarray,
        rectified: np.ndarray,
        *,
        world_offset_xy: tuple[float, float] = (0.0, 0.0),
    ) -> list[tuple[float, float]]:
        """已组装单应矩阵 + 已去畸变像素 → 世界 mm（一切像素→世界求交的唯一实现）。

        world_offset_xy（issue #1863）：世界系偏移校正——出口统一减去它（与
        world_to_pixel 的加回互逆）；缺省 (0,0) 保持未校正语义。
        """
        inv = np.linalg.inv(matrix)
        points = np.column_stack([rectified, np.ones(len(rectified))])
        world = (inv @ points.T).T
        offset_x, offset_y = world_offset_xy
        return [(float(p[0] / p[2]) - offset_x, float(p[1] / p[2]) - offset_y) for p in world]

    def world_to_pixel(
        self,
        x_mm: float,
        y_mm: float,
        *,
        capture_pose: RobotPose,
        plane_touch_z: float,
    ) -> tuple[float, float]:
        """世界 mm → 去畸变像素（重投影；标定残差与测试 oracle 共用）。

        与 transform 互逆：入参先加回 world_offset_mm（issue #1863）。
        """
        matrix = self.columns_for(capture_pose, plane_touch_z)
        homog = matrix @ np.array([x_mm + self.world_offset_mm[0], y_mm + self.world_offset_mm[1], 1.0])
        return (float(homog[0] / homog[2]), float(homog[1] / homog[2]))

    def transform_angle(
        self,
        corners_px: list[tuple[float, float]],
        *,
        capture_pose: RobotPose,
        plane_touch_z: float,
    ) -> float:
        """4 角点像素 → 世界系规范角（度，[-45°, 45°)；mod-90 折叠 + 4θ 圆平均）。

        规范角数学是 HomographyModel 与本模型共用的任务域原语，单一实现见
        robot_protocol.placement_math.canonical_angle_from_corners（issue #386
        口径，#717 下沉底座）。
        """
        world_pts = self.transform_points(corners_px, capture_pose=capture_pose, plane_touch_z=plane_touch_z)
        return canonical_angle_from_corners(world_pts)

    def estimate_plane_touch_z(
        self,
        area_px: float,
        center_px: tuple[float, float],
        *,
        capture_pose: RobotPose,
        size_mm: float,
    ) -> float:
        """由掩码像素面积估计方形所在平面的接触高度（单目估高，面积口径 #639）。

        尺寸先验用面积（size_mm²）而非边长：边界检测偏差对面积近似二阶小量，
        对边长是一阶污染（旧边长口径因掩码含侧面色带系统性偏高 ~8.5mm）。
        掩码面积在**畸变图像**上量得，先按质心处畸变映射的局部 Jacobian 折算
        到去畸变像素域，再按「世界 mm → 去畸变像素」单应的 Jacobian 行列式
        换算为世界面积（透视非均匀性为 (s/D)² 阶小量）；世界面积随假定平面
        高度单调递减，对「世界面积 − size²」二分求根；无需迭代初值，帧帧独立。
        """
        # 二分边界（相对锚定接触高度）：下界 −0.60m 覆盖台面/槽底（锚定在块顶、
        # 块高厘米级 + 台面落差），上界 +0.35m 覆盖拍照高度附近的悬空异常（叠块）；
        # 越界即像素面积与尺寸先验矛盾，显式报错（不静默夹取）。
        lo = self.anchor_touch_z - 0.60
        hi = self.anchor_touch_z + 0.35
        area_prior_mm2 = size_mm * size_mm
        cu, cv = center_px
        eps = 1.0  # px：差分步长，求畸变映射在质心处的局部线性缩放
        rectified = self.rectify_pixels([(cu, cv), (cu + eps, cv), (cu - eps, cv), (cu, cv + eps), (cu, cv - eps)])
        center_rect = rectified[:1]
        # 畸变映射 raw→rectified 的数值 Jacobian：面积随域变换按行列式缩放
        dr_du = (rectified[1] - rectified[2]) / (2.0 * eps)
        dr_dv = (rectified[3] - rectified[4]) / (2.0 * eps)
        det_undistort = abs(float(dr_du[0] * dr_dv[1] - dr_du[1] * dr_dv[0]))
        area_rect_px = area_px * det_undistort
        # 二分循环外预组装：前两列与 XY 平移项不随假定平面高度变化，循环内只
        # 线性更新第三列（h3 = h3_base + t·w，与 columns_for 的
        # h3 = h3_ref + t·w − Δx·h1 − Δy·h2 恒等，Δx/Δy/Δz 固定后并入 h3_base）
        h1 = np.array(self.h1, dtype=np.float64)
        h2 = np.array(self.h2, dtype=np.float64)
        w = np.array(self.w, dtype=np.float64)
        dx_mm = (capture_pose.x - self.reference_pose.x) * 1000.0
        dy_mm = (capture_pose.y - self.reference_pose.y) * 1000.0
        dz = capture_pose.z - self.reference_pose.z
        h3_base = np.array(self.h3_ref, dtype=np.float64) - dx_mm * h1 - dy_mm * h2

        def world_area(plane: float) -> float:
            """假定平面高度下，该掩码面积对应的世界面积（mm²）。"""
            h3 = h3_base + (dz - (plane - self.anchor_touch_z)) * w
            matrix = np.column_stack([h1, h2, h3])
            cx, cy = self._intersect_with_matrix(matrix, center_rect, world_offset_xy=self.world_offset_mm)[0]
            # 质心世界点处世界→像素单应的 Jacobian（u = r0·p/r2·p 型透视除法）：
            # ∂(u,v)/∂(X,Y) 的行列式即局部面积缩放，世界面积 = 像素面积 / |detJ|
            r0, r1, r2 = matrix
            d = r2[0] * cx + r2[1] * cy + r2[2]
            u = (r0[0] * cx + r0[1] * cy + r0[2]) / d
            v = (r1[0] * cx + r1[1] * cy + r1[2]) / d
            det_j = ((r0[0] - u * r2[0]) * (r1[1] - v * r2[1]) - (r0[1] - u * r2[1]) * (r1[0] - v * r2[0])) / (d * d)
            return area_rect_px / abs(det_j)

        if world_area(lo) <= area_prior_mm2 or world_area(hi) >= area_prior_mm2:
            raise ValueError("方块像素面积超出模型可解释范围（尺寸先验与画面不符）")
        # 40 次：0.95m 区间 / 2^40 ≈ 8.6e-13m，float64 米级坐标再往下即空转，
        # 已留约 3 个数量级余量（issue #593）
        for _ in range(40):
            mid = 0.5 * (lo + hi)
            if world_area(mid) > area_prior_mm2:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)

    # ─── 序列化 ───

    def to_dict(self) -> dict:
        result = {
            "focal_px": self.focal_px,
            "principal_u": self.principal_u,
            "principal_v": self.principal_v,
            "distortion": list(self.distortion),
            "h1": list(self.h1),
            "h2": list(self.h2),
            "h3_ref": list(self.h3_ref),
            "w": list(self.w),
            "reference_pose": self.reference_pose.to_dict(),
            "anchor_touch_z": self.anchor_touch_z,
            "quality": {
                "reprojection_error_px": self.quality.reprojection_error_px,
                "tier_consistency_px": self.quality.tier_consistency_px,
                "point_count": self.quality.point_count,
                "tier_count": self.quality.tier_count,
            },
        }
        # 世界偏移（issue #1863）：非零才落键——「键出现语义即格式」（issue #399 同款，
        # intrinsics_estimate 先例）：零偏移（未校正）不落键 → 与旧文件字节级兼容
        # （load 重算内容 sha 用 to_dict，旧 golden/现场存量模型不受影响）；
        # 键一旦出现即进内容指纹——改偏移 = 新指纹 = 依赖模型的旧经验自动失效。
        if self.world_offset_mm != (0.0, 0.0):
            result["world_offset_mm"] = [float(self.world_offset_mm[0]), float(self.world_offset_mm[1])]
        return result

    @classmethod
    def from_dict(cls, data: dict) -> GlobalCameraModel:
        quality = CameraModelQuality(
            reprojection_error_px=float(data["quality"]["reprojection_error_px"]),
            tier_consistency_px=float(data["quality"]["tier_consistency_px"]),
            point_count=int(data["quality"]["point_count"]),
            tier_count=int(data["quality"]["tier_count"]),
        )
        return cls(
            focal_px=float(data["focal_px"]),
            principal_u=float(data["principal_u"]),
            principal_v=float(data["principal_v"]),
            distortion=tuple(float(v) for v in data["distortion"]),
            h1=tuple(float(v) for v in data["h1"]),
            h2=tuple(float(v) for v in data["h2"]),
            h3_ref=tuple(float(v) for v in data["h3_ref"]),
            w=tuple(float(v) for v in data["w"]),
            reference_pose=RobotPose.from_dict(data["reference_pose"]),
            anchor_touch_z=float(data["anchor_touch_z"]),
            quality=quality,
            # issue #1863：旧 JSON 无该键读 (0,0)（未校正缺省，缺省兼容读）
            world_offset_mm=tuple(float(v) for v in data.get("world_offset_mm", (0.0, 0.0))),
        )

    # ─── 标定求解 ───

    @classmethod
    def calibrate(
        cls,
        tiers: list[SweepTier],
        *,
        reference_pose: RobotPose,
        anchor_touch_z: float,
        focal_px: float,
        image_size: tuple[int, int],
        solve_distortion: bool = True,
    ) -> GlobalCameraModel:
        """从多档扫点观测求解结构参数与畸变系数。

        外层 Nelder-Mead 优化畸变系数（目标 = 结构模型正向重投影残差平方和），
        内层对给定畸变系数做结构化 DLT（12 未知量跨档共享）线性求解。
        至少 2 档、每档 ≥MIN_POINTS_PER_TIER 点（工程鲁棒性阈值：4 点/档即唯一可解，
        6 点是噪声/畸变可辨识/一致性冗余所需的保守点数，非求解数学下限）；档间法兰
        Z 须互异（相对距离约束需要）。

        solve_distortion=False（issue #670 期 1）：跳过畸变优化（Nelder-Mead）、
        直接零畸变结构求解——质量指标（重投影/跨档一致性）计算路径不变，只是
        畸变系数恒为 (0,0,0,0)。默认 True，既有行为零变化。
        """
        if cv2 is None:
            raise RuntimeError("opencv-python 未安装")
        if len(tiers) < 2:
            raise ValueError("多高度标定至少需要 2 档扫点")
        if any(len(tier.point_pairs) < MIN_POINTS_PER_TIER for tier in tiers):
            raise ValueError(f"每档扫点至少需要 {MIN_POINTS_PER_TIER} 个点对")
        z_values = sorted(tier.flange_z for tier in tiers)
        if any(b - a < 1e-4 for a, b in zip(z_values, z_values[1:])):
            raise ValueError("各档法兰 Z 过于接近，无法约束高度维")
        if abs(reference_pose.z - tiers[0].flange_z) > 1e-4:
            raise ValueError("第 0 档（标准高度档）法兰 Z 须等于基准位姿 Z")
        width, height = image_size
        principal = (width / 2.0, height / 2.0)
        camera_matrix = np.array(
            [[focal_px, 0.0, principal[0]], [0.0, focal_px, principal[1]], [0.0, 0.0, 1.0]],
            dtype=np.float64,
        )
        # 预组装：世界点直接用 mm、像素用 px、相对距离 t 用 mm——三个量级同阶
        # （10²~10⁵），float64 条件数余量充足，不做归一化换算（消灭换算 bug 类）。
        # t 若用米（0~0.1）会远小于其他量级，让「h1=h2≈0 的退化族」成为廉价
        # 零空间方向、SVD 被劫持，故必须用 mm。
        blocks = []
        for tier in tiers:
            world = np.array([pair[1] for pair in tier.point_pairs], dtype=np.float64)
            pixels = np.array([pair[0] for pair in tier.point_pairs], dtype=np.float64).reshape(-1, 1, 2)
            blocks.append(
                {
                    "world": world,
                    "pixels": pixels,
                    "t_mm": (tier.flange_z - reference_pose.z) * 1000.0,
                }
            )

        def solve_structure(distortion: np.ndarray):
            """给定畸变系数：去畸变 + 结构化 DLT，解即真值约定（w 存储前换每米）。

            一并返回各档去畸变结果，供最终一次求解后的质量指标复用
            （残差计算本就需要它，返回零额外成本）。
            """
            rows = []
            rectified_blocks = []
            for block in blocks:
                rectified = cv2.undistortPoints(block["pixels"], camera_matrix, distortion, None, camera_matrix)
                rectified = rectified.reshape(-1, 2)
                rectified_blocks.append(rectified)
                t = block["t_mm"]
                for (x, y), (u, v) in zip(block["world"], rectified):
                    # 未知量布局：[h1x h1y h1z | h2x h2y h2z | h3rx h3ry h3rz | wx wy wz]
                    # v 行：X·h1y + Y·h2y + h3ry + t·wy − v·(X·h1z + Y·h2z + h3rz + t·wz) = 0
                    row1 = np.zeros(_STRUCT_DIM)
                    row1[1], row1[4] = x, y
                    row1[7], row1[10] = 1.0, t
                    row1[2], row1[5] = -v * x, -v * y
                    row1[8], row1[11] = -v, -v * t
                    rows.append(row1)
                    # u 行：X·h1x + Y·h2x + h3rx + t·wx − u·(X·h1z + Y·h2z + h3rz + t·wz) = 0
                    row2 = np.zeros(_STRUCT_DIM)
                    row2[0], row2[3] = x, y
                    row2[6], row2[9] = 1.0, t
                    row2[2], row2[5] = -u * x, -u * y
                    row2[8], row2[11] = -u, -u * t
                    rows.append(row2)
            _, _, vt = np.linalg.svd(np.array(rows) / np.linalg.norm(rows, axis=1, keepdims=True))
            solution = vt[-1]
            sse = 0.0
            for block, rectified in zip(blocks, rectified_blocks):
                h3 = solution[6:9] + block["t_mm"] * solution[9:12]
                hom = np.column_stack([solution[0:3], solution[3:6], h3])
                pts = np.column_stack([block["world"], np.ones(len(block["world"]))])
                proj = (hom @ pts.T).T
                proj = proj[:, :2] / proj[:, 2:3]
                sse += float(np.sum((proj - rectified) ** 2))
            h1 = solution[0:3]
            h2 = solution[3:6]
            h3_ref = solution[6:9]
            w = solution[9:12] * 1000.0  # 方程内 t 用 mm（w 为每毫米增量），存储换算为每米
            return (h1, h2, h3_ref, w), sse, rectified_blocks

        distortion0 = np.zeros(DIST_COUNT)
        if solve_distortion:
            # 畸变系数物理范围钳位（k1/k2 径向、p1/p2 切向）：标定信号弱时防 runaway
            distortion_bounds = np.array([(-0.6, 0.6), (-0.6, 0.6), (-0.05, 0.05), (-0.05, 0.05)])
            distortion = _nelder_mead(lambda d: solve_structure(d)[1], distortion0, step=0.03, bounds=distortion_bounds)
        else:
            # issue #670 期 1：关闭畸变求解 → 直接零畸变结构求解
            distortion = distortion0
        structure, _, rectified_blocks = solve_structure(distortion)
        h1, h2, h3_ref, w = structure

        # 质量指标：结构模型重投影误差（px）——去畸变结果复用最终一次结构求解产出
        total_err = []
        for block, rectified in zip(blocks, rectified_blocks):
            h3 = h3_ref + (block["t_mm"] / 1000.0) * w
            hom = np.column_stack([h1, h2, h3])
            pts = np.column_stack([block["world"], np.ones(len(block["world"]))])
            proj = (hom @ pts.T).T
            proj = proj[:, :2] / proj[:, 2:3]
            total_err.append(proj - rectified)
        all_err = np.concatenate(total_err)
        reproj = float(np.mean(np.linalg.norm(all_err, axis=1)))

        # 数据自检（#590 spec：三档第三列应共线、前两列应重合）：各档「自由」拟合
        # 单应按前两列对齐比例后，检验前两列离散度与第三列对直线拟合的偏离——
        # 方块被碰/朝向漂移表现为两者显著升高。报为重投影 px。
        free_homographies = []
        for block, rectified in zip(blocks, rectified_blocks):
            free, _ = cv2.findHomography(block["world"], rectified, 0)
            free_homographies.append(free)
        aligned = []
        anchor_front = free_homographies[0][:, :2].flatten()
        for free in free_homographies:
            front = free[:, :2].flatten()
            scale = float(np.dot(front, anchor_front) / np.dot(front, front))
            aligned.append(free * scale)
        h1_avg = np.mean([mat[:, 0] for mat in aligned], axis=0)
        h2_avg = np.mean([mat[:, 1] for mat in aligned], axis=0)
        t_array = np.array([block["t_mm"] for block in blocks], dtype=np.float64)
        h3_matrix = np.array([mat[:, 2] for mat in aligned])
        # 最小二乘直线 h3(t) = a + t·b
        t_centered = t_array - t_array.mean()
        b_line = np.tensordot(t_centered, h3_matrix - h3_matrix.mean(axis=0), axes=(0, 0)) / np.dot(
            t_centered, t_centered
        )
        a_line = h3_matrix.mean(axis=0) - t_array.mean() * b_line
        consistency_err = []
        for block, rectified, t in zip(blocks, rectified_blocks, t_array):
            predicted = np.column_stack([h1_avg, h2_avg, a_line + t * b_line])
            pts = np.column_stack([block["world"], np.ones(len(block["world"]))])
            proj = (predicted @ pts.T).T
            proj = proj[:, :2] / proj[:, 2:3]
            consistency_err.append(np.linalg.norm(proj - rectified, axis=1))
        consistency = float(np.mean(np.concatenate(consistency_err)))

        point_count = sum(len(block["world"]) for block in blocks)
        model = cls(
            focal_px=float(focal_px),
            principal_u=float(principal[0]),
            principal_v=float(principal[1]),
            distortion=tuple(float(v) for v in distortion),
            h1=tuple(float(v) for v in h1),
            h2=tuple(float(v) for v in h2),
            h3_ref=tuple(float(v) for v in h3_ref),
            w=tuple(float(v) for v in w),
            reference_pose=replace(reference_pose),
            anchor_touch_z=float(anchor_touch_z),
            quality=CameraModelQuality(
                reprojection_error_px=reproj,
                tier_consistency_px=consistency,
                point_count=point_count,
                tier_count=len(tiers),
            ),
        )
        return model


# ─── 有效焦距自动估计（issue #1811：多档扫点推导有效像素焦距，替代镜头标称）───


@dataclass(frozen=True)
class MetricIntrinsicsEstimate:
    """结构估计诊断：由模型结构列导出的米制三维内参（fx/fy/主点/skew）。

    fx/fy/主点/skew 是结构估计诊断量；本批模型仍为单一焦距表示，归一化焦距
    取 ``sqrt(fx·fy)``。estimated 表示由扫点数据推导，不表示实机量具校准。
    """

    fx_px: float
    fy_px: float
    principal_u_px: float
    principal_v_px: float
    skew_px: float
    condition: float  # 投影块 A 的条件数（结构退化诊断）

    @property
    def focal_px(self) -> float:
        return sqrt(self.fx_px * self.fy_px)


def estimate_metric_intrinsics(model: GlobalCameraModel) -> MetricIntrinsicsEstimate:
    """从模型结构列估计米制三维内参（issue #1811 数学契约）。

    h1/h2 乘世界 XY 毫米、w 乘相对高度米，构造同为米制的三维线性投影块
    ``A = [1000·h1, 1000·h2, −w] = s·K·R``；则

        B = A·Aᵀ / (A·Aᵀ)[2,2] = K·Kᵀ

    （R 正交、K 底行 [0,0,1]），对 B 做 Choletsky 型展开解 fx/fy/主点/skew。
    前提：相机固定朝向（结构模型假设）、实际档位 Z 互异（w 列有约束）、
    XY 扫点非共线（h1/h2 可辨识）——退化即显式报错。
    """
    a = np.column_stack((1000.0 * np.asarray(model.h1), 1000.0 * np.asarray(model.h2), -np.asarray(model.w)))
    if not np.isfinite(a).all() or np.linalg.matrix_rank(a) < 3:
        raise ValueError("标定投影退化，无法估计焦距")
    gram = a @ a.T
    if gram[2, 2] <= 0:
        raise ValueError("标定投影尺度无效")
    gram /= gram[2, 2]
    cx, cy = float(gram[0, 2]), float(gram[1, 2])
    fy2 = float(gram[1, 1] - cy * cy)
    if fy2 <= 0:
        raise ValueError("纵向焦距不可解")
    fy = sqrt(fy2)
    skew = float((gram[0, 1] - cx * cy) / fy)
    fx2 = float(gram[0, 0] - cx * cx - skew * skew)
    if fx2 <= 0:
        raise ValueError("横向焦距不可解")
    estimate = MetricIntrinsicsEstimate(sqrt(fx2), fy, cx, cy, skew, float(np.linalg.cond(a)))
    if not all(isfinite(v) for v in (estimate.fx_px, fy, cx, cy, skew, estimate.condition)):
        raise ValueError("焦距估计包含非有限数")
    return estimate


def renormalize_focal(model: GlobalCameraModel, focal_px: float) -> GlobalCameraModel:
    """把模型归一化尺度换到估计焦距（等价重参数化，几何逐点不变）。

    去畸变在归一化域进行：焦距乘 s 时畸变系数按 ``k1·s², k2·s⁴, p1·s, p2·s``
    同步变换，则 rectify_pixels/transform_points/optical_footprint_xy 全视野
    逐点不变（数值精度内）。主点沿用求解时主点——估计主点只作诊断，不塞回
    畸变矩阵（否则等价重参数化不成立）；h1/h2/h3_ref/w 保持原值。
    """
    if not isfinite(focal_px) or focal_px <= 0 or model.focal_px <= 0:
        raise ValueError("焦距归一化尺度必须为正有限数")
    scale = focal_px / model.focal_px
    k1, k2, p1, p2 = model.distortion
    return replace(
        model,
        focal_px=focal_px,
        distortion=(k1 * scale**2, k2 * scale**4, p1 * scale, p2 * scale),
    )


@dataclass(frozen=True)
class IntrinsicsQualityPolicy:
    """焦距估计质量闸（工程初值，issue #1811；现场经验积累后校准）。

    heldout_gate_px 必填：与标定质量门同源——生产由编排层传
    ``QUALITY_GATE_PX × 图宽 / GATE_REFERENCE_WIDTH_PX`` 换算值（常量唯一声明在
    calibration/homography/sweep，本模块按依赖方向不引用上游；必填消除两处
    独立魔法数的漂移可能）。
    """

    heldout_gate_px: float  # 留出点重投影 RMS 闸（= 标定质量门按图宽换算）
    max_subset_focal_spread: float = 0.05  # 各留出子集 focal 相对全量估计的最大偏差
    max_fx_fy_relative_gap: float = 0.05  # fx/fy 相对差上界
    max_skew_over_focal: float = 0.02  # |skew|/f 上界


# 诊断状态词表：estimated=估计通过；unstable=估计可得但验证失败（离散度/fx-fy/
# skew/held-out 超闸）；unobservable=数据不足以支撑估计或留出验证（不自造采集步骤）。
# 存档无诊断字段的旧模型对外展示 not_estimated（API 层推断，非本词表成员）。
INTRINSICS_STATUSES = ("estimated", "unstable", "unobservable")


@dataclass(frozen=True)
class IntrinsicsDiagnostics:
    """一次标定会话的有效焦距估计诊断（与模型一次写入存档，issue #1811）。

    status 受 INTRINSICS_STATUSES 词表约束（构造期校验，拼错即报错——词表
    同时被存档/API/前端 i18n 键消费）。
    """

    status: str  # estimated | unstable | unobservable
    normalization_focal_px: float  # 本轮求解的归一化初值（config.camera_focal_px）
    estimated_focal_px: float | None = None  # sqrt(fx·fy)；unobservable 可为 None
    fx_px: float | None = None
    fy_px: float | None = None
    principal_u_px: float | None = None
    principal_v_px: float | None = None
    skew_px: float | None = None
    condition: float | None = None  # 全量结构投影块条件数（退化程度诊断，不作闸）
    tier_span_m: float = 0.0  # 实际档高跨度（各档法兰 Z 极差）
    point_count: int = 0
    subset_focal_spread: float | None = None  # 留出子集 focal 相对全量的最大相对偏差
    heldout_rms_px: float | None = None  # 留出点重投影 RMS（px）
    failure_reason: str | None = None  # unstable/unobservable 的原因

    def __post_init__(self) -> None:
        if self.status not in INTRINSICS_STATUSES:
            raise ValueError(f"未知焦距估计状态 {self.status!r}（词表 {INTRINSICS_STATUSES}）")

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "normalization_focal_px": self.normalization_focal_px,
            "estimated_focal_px": self.estimated_focal_px,
            "fx_px": self.fx_px,
            "fy_px": self.fy_px,
            "principal_u_px": self.principal_u_px,
            "principal_v_px": self.principal_v_px,
            "skew_px": self.skew_px,
            "condition": self.condition,
            "tier_span_m": self.tier_span_m,
            "point_count": self.point_count,
            "subset_focal_spread": self.subset_focal_spread,
            "heldout_rms_px": self.heldout_rms_px,
            "failure_reason": self.failure_reason,
        }

    @classmethod
    def from_dict(cls, data: dict) -> IntrinsicsDiagnostics:
        return cls(
            status=str(data["status"]),
            normalization_focal_px=float(data["normalization_focal_px"]),
            **{
                key: (None if data[key] is None else float(data[key]))
                for key in (
                    "estimated_focal_px",
                    "fx_px",
                    "fy_px",
                    "principal_u_px",
                    "principal_v_px",
                    "skew_px",
                    "condition",
                    "tier_span_m",
                    "subset_focal_spread",
                    "heldout_rms_px",
                )
            },
            point_count=int(data["point_count"]),
            failure_reason=(None if data["failure_reason"] is None else str(data["failure_reason"])),
        )


def _heldout_split(tiers: list[SweepTier], fold: int) -> tuple[list[SweepTier], list[SweepTier]]:
    """确定性分层划分：第 fold 组（fold∈{0,1,2}）取每档 ``i % 3 == fold`` 的前
    ``n//3`` 个点作留出集，其余为训练集（每档保留 ≥MIN_POINTS_PER_TIER 的可留出
    前提由调用方校验）。"""

    def holdout_indices(n: int) -> list[int]:
        return [i for i in range(n) if i % 3 == fold][: n // 3]

    train: list[SweepTier] = []
    holdout: list[SweepTier] = []
    for tier in tiers:
        hold = set(holdout_indices(len(tier.point_pairs)))
        train.append(
            SweepTier(
                flange_z=tier.flange_z,
                point_pairs=tuple(pair for i, pair in enumerate(tier.point_pairs) if i not in hold),
            )
        )
        holdout.append(
            SweepTier(
                flange_z=tier.flange_z,
                point_pairs=tuple(pair for i, pair in enumerate(tier.point_pairs) if i in hold),
            )
        )
    return train, holdout


def _tier_projection_errors_px(model: GlobalCameraModel, tier: SweepTier) -> list[float]:
    """模型对一档点对的正向重投影误差（px）：像素先按模型去畸变，与世界→像素
    公开投影（world_to_pixel）比较——投影公式单点复用，不内联齐次除法。拍照
    位姿取「参考位姿 XY/姿态、当档法兰 Z」，目标面 = 锚定面（t = 当档抬升，
    与求解时 t_mm 逐点一致）。"""
    capture_pose = replace(model.reference_pose, z=tier.flange_z)
    rectified = model.rectify_pixels([pair[0] for pair in tier.point_pairs])
    errors = []
    for (x_mm, y_mm), (ru, rv) in zip((pair[1] for pair in tier.point_pairs), rectified):
        pu, pv = model.world_to_pixel(x_mm, y_mm, capture_pose=capture_pose, plane_touch_z=model.anchor_touch_z)
        errors.append(hypot(pu - ru, pv - rv))
    return errors


def _diagnostics(
    status: str,
    base: dict,
    full: MetricIntrinsicsEstimate | None,
    *,
    failure_reason: str | None = None,
    subset_focal_spread: float | None = None,
    heldout_rms_px: float | None = None,
) -> IntrinsicsDiagnostics:
    """诊断组装单点：统一填充「会话统计（base）+ 全量结构量（full）」公共前缀，
    各判定分支只传差异字段（failure_reason / 留出指标）——增删诊断字段只改此处。"""
    return IntrinsicsDiagnostics(
        status=status,
        failure_reason=failure_reason,
        subset_focal_spread=subset_focal_spread,
        heldout_rms_px=heldout_rms_px,
        **base,
        **(
            {}
            if full is None
            else {
                "estimated_focal_px": full.focal_px,
                "fx_px": full.fx_px,
                "fy_px": full.fy_px,
                "principal_u_px": full.principal_u_px,
                "principal_v_px": full.principal_v_px,
                "skew_px": full.skew_px,
                "condition": full.condition,
            }
        ),
    )


def estimate_calibrated_intrinsics(
    model: GlobalCameraModel,
    tiers: list[SweepTier],
    *,
    image_size: tuple[int, int],
    solve_distortion: bool,
    policy: IntrinsicsQualityPolicy,
) -> IntrinsicsDiagnostics:
    """有效焦距估计唯一协调入口（issue #1811，纯函数无 I/O）。

    消费已通过现有畸变闸与质量闸的最终候选模型：全量估计 + 3 组确定性分层留出
    验证（训练子集复用 calibrate 验证性拟合，不重复完整数据拟合）；solve_distortion
    取本次最终候选的实际状态——已被畸变可辨识性闸收缩为零畸变的模型不得在子集
    重新解畸变。生产求解不读仿真真实 FOV；估计不稳定/不可辨识时如实返回诊断，
    是否发布由编排层（calibration/homography/sweep）裁决。
    """
    point_count = sum(len(tier.point_pairs) for tier in tiers)
    tier_span = max(tier.flange_z for tier in tiers) - min(tier.flange_z for tier in tiers)
    base = dict(
        normalization_focal_px=float(model.focal_px),
        tier_span_m=float(tier_span),
        point_count=point_count,
    )
    try:
        full = estimate_metric_intrinsics(model)
    except ValueError as exc:
        return _diagnostics(
            "unobservable",
            base,
            None,
            failure_reason=f"全量结构估计退化（档高跨度 {tier_span * 1000.0:.0f}mm）: {exc}",
        )
    # 结构诊断闸（全量估计自带）：fx/fy 相对差与 skew/f 超阈 → 结构不自洽于
    # 单一焦距针孔模型，估计不可信
    fx_fy_gap = abs(full.fx_px - full.fy_px) / full.focal_px
    skew_ratio = abs(full.skew_px) / full.focal_px
    if fx_fy_gap > policy.max_fx_fy_relative_gap:
        return _diagnostics(
            "unstable",
            base,
            full,
            failure_reason=f"fx/fy 相对差 {fx_fy_gap:.1%} 超过 {policy.max_fx_fy_relative_gap:.0%}（结构不自洽）",
        )
    if skew_ratio > policy.max_skew_over_focal:
        return _diagnostics(
            "unstable",
            base,
            full,
            failure_reason=f"|skew|/f = {skew_ratio:.1%} 超过 {policy.max_skew_over_focal:.0%}（轴不正交）",
        )
    # 留出验证可用性：每档 n 点须满足 n − n//3 ≥ MIN_POINTS_PER_TIER 且 n//3 ≥ 1
    thin = [
        len(tier.point_pairs)
        for tier in tiers
        if len(tier.point_pairs) - len(tier.point_pairs) // 3 < MIN_POINTS_PER_TIER or len(tier.point_pairs) // 3 < 1
    ]
    if thin:
        return _diagnostics(
            "unobservable",
            base,
            full,
            failure_reason=(
                f"每档点数 {min(thin)} 不足以分层留出验证"
                f"（需每档 ≥ {MIN_POINTS_PER_TIER + 2} 点：训练保 {MIN_POINTS_PER_TIER} + 留出 ≥2）"
            ),
        )
    # 3 组确定性分层留出：训练子集拟合 → 子集焦距离散度 + 留出点像素误差
    subset_focals: list[float] = []
    heldout_errors: list[float] = []
    for fold in range(3):
        train, holdout = _heldout_split(tiers, fold)
        try:
            sub_model = GlobalCameraModel.calibrate(
                train,
                reference_pose=model.reference_pose,
                anchor_touch_z=model.anchor_touch_z,
                focal_px=model.focal_px,
                image_size=image_size,
                solve_distortion=solve_distortion,
            )
            subset_focals.append(estimate_metric_intrinsics(sub_model).focal_px)
        except ValueError as exc:
            return _diagnostics(
                "unstable",
                base,
                full,
                failure_reason=f"留出子集（fold {fold}）拟合退化: {exc}",
            )
        for tier in holdout:
            heldout_errors.extend(_tier_projection_errors_px(sub_model, tier))
    spread = max(abs(f - full.focal_px) for f in subset_focals) / full.focal_px
    heldout_rms = sqrt(sum(e * e for e in heldout_errors) / len(heldout_errors))
    if spread > policy.max_subset_focal_spread:
        return _diagnostics(
            "unstable",
            base,
            full,
            subset_focal_spread=spread,
            heldout_rms_px=heldout_rms,
            failure_reason=f"留出子集焦距最大偏差 {spread:.1%} 超过 {policy.max_subset_focal_spread:.0%}",
        )
    if heldout_rms > policy.heldout_gate_px:
        return _diagnostics(
            "unstable",
            base,
            full,
            subset_focal_spread=spread,
            heldout_rms_px=heldout_rms,
            failure_reason=f"留出点重投影 RMS {heldout_rms:.2f}px 超过质量门 {policy.heldout_gate_px:.1f}px",
        )
    return _diagnostics(
        "estimated",
        base,
        full,
        subset_focal_spread=spread,
        heldout_rms_px=heldout_rms,
    )


__all__ = [
    "INTRINSICS_STATUSES",
    "CameraModelQuality",
    "GlobalCameraModel",
    "IntrinsicsDiagnostics",
    "IntrinsicsQualityPolicy",
    "MIN_POINTS_PER_TIER",
    "MetricIntrinsicsEstimate",
    "SweepTier",
    "estimate_calibrated_intrinsics",
    "estimate_metric_intrinsics",
    "renormalize_focal",
]
