"""放置自动补偿数学：独立 yaw 递推与工具朝向系推压经验。

与六自由度放置校正（placement.py）的关系：
- 六自由度校正产出 ΔT_mean（人工点动样本均值），管"示教时刻的系统误差"；
- 本模块独立估计块-框相对角 yaw，以及跨托盘共享的工具朝向系 forward/left；
- 最终放置先完成局部校正和全部世界 yaw，再按最终工具朝向施加世界系 XY。

观测边界（2D 视觉复检）：XY 与 yaw 可测，Z/roll/pitch 恒等。
yaw 误差口径（issue #268）：块-框相对角（复检块角 − 同托盘框角）——产品要的量，
参考系稳定（框角不随源区块朝向跳变），天然只有几度、远离 ±45° 折叠边界。
旧口径「复检角 − 抓取角」是搬运旋转，含故意执行的转正动作，仅作诊断量保留。
工具推压与实际放置朝向的领域模型见 docs/design/10-tool-push-heading-compensation.md。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from embodied_agent.calibration.placement import RigidCorrection
from embodied_agent.robot.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose, quaternion_multiply, rotate_vector

# 抓取角耦合回归（issue #268）：样本量/角度跨度门槛与显著性判据
REGRESSION_MIN_SAMPLES = 6
REGRESSION_MIN_SPAN_DEG = 30.0
REGRESSION_SIGNIFICANCE_MM = 0.3

# 工具推压自适应幅值门（issue #547 闸③）：硬拒收（reject_radius_m）之下再设一道软门。
# 现场实锤（2026-08-19 会话回放）：板动后几何污染残差逐条仅 1~5mm，单样本硬拒收全部
# 放行，alpha 积分无上限累积到 6.3mm。软门阈值 = max(地板值, k×噪声 EMA)：
# - 地板值 3mm：检测噪声（~1mm，issue #142）之上、用户拍板的 cm 级"超大偏差"之下；
# - 首样本同样受闸（用户拍板）：无噪声尺度时按地板值裁决；
# - 范式迁移逃逸（保"学得快"）：连续 REGIME_SHIFT_STREAK 条同向（夹角 ≤45°）超门增量
#   判定为真实误差台阶而非污染，均值全量追加入账；方向反转或硬拒收即清零待定链。
GATE_FLOOR_M = 0.003
GATE_K = 3.0
REGIME_SHIFT_STREAK = 3
_REGIME_DIRECTION_COS_MIN = math.cos(math.radians(45.0))


def frame_yaw_error_deg(*, recheck_angle_deg: float, tray_angle_deg: float) -> float:
    """yaw 误差 = 复检块角 − 同托盘框角（块-框相对角，mod 90 折叠）。

    学习反馈的唯一 yaw 口径（issue #268）：产品要的是"块在框里摆正"，框角是
    稳定的参考（不随源区块的随机朝向跳变），真值天然只有几度，远离 ±45° 折叠边界。
    框角取放前现测的托盘检测角（底板层规范角），托盘不动则跨复检有效。
    """
    return wrap_yaw_deviation_deg(recheck_angle_deg - tray_angle_deg)


def transport_rotation_deg(*, recheck_angle_deg: float, pick_angle_deg: float) -> float:
    """搬运旋转 = 复检块角 − 抓取角（mod 90 折叠）。纯诊断量，不进反馈回路。

    该值含"为转正而故意执行的旋转"（放置 yaw 恒定设计下逐块合法变化），
    不能作为误差学习（issue #268：旧口径把它当误差，形成自我强化的假补偿循环）；
    它的价值是监控搬运滑移——块随法兰的跟随性好坏。
    """
    return wrap_yaw_deviation_deg(recheck_angle_deg - pick_angle_deg)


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


@dataclass(frozen=True)
class ToolPushEstimator:
    """单一工具推压向量的积分估计器；所有托盘与世界位置共享。

    自适应幅值门（issue #547 闸③）：noise_ema_m 是已入账增量模长的运行尺度；
    outlier_streak/outlier_sum_* 是软门拒收的待定链（范式迁移判据），仅在内存与
    落盘快照中作计数证据，不参与修正量计算直到迁移触发。
    """

    alpha: float = 0.5
    reject_radius_m: float = 0.02
    correction: ToolPushCorrection = field(default_factory=ToolPushCorrection)
    sample_count: int = 0
    noise_ema_m: float | None = None
    outlier_streak: int = 0
    outlier_sum_forward_m: float = 0.0
    outlier_sum_left_m: float = 0.0

    def __post_init__(self) -> None:
        if not 0.0 < self.alpha <= 1.0:
            raise ValueError("工具推压学习率必须在 (0, 1] 内")
        if not math.isfinite(self.reject_radius_m) or self.reject_radius_m <= 0.0:
            raise ValueError("工具推压拒收半径必须是正有限数")
        if self.sample_count < 0:
            raise ValueError("工具推压样本数不能为负数")
        if self.noise_ema_m is not None and not math.isfinite(self.noise_ema_m):
            raise ValueError("噪声尺度必须是有限数或 None")
        if self.outlier_streak < 0:
            raise ValueError("范式迁移待定链长度不能为负数")

    def _gate_threshold_m(self) -> float:
        """软门阈值：max(地板值, k×噪声尺度)；无尺度（开局）按地板值。"""
        if self.noise_ema_m is None:
            return GATE_FLOOR_M
        return max(GATE_FLOOR_M, GATE_K * self.noise_ema_m)

    def _clear_streak(self) -> ToolPushEstimator:
        if self.outlier_streak == 0:
            return self
        return ToolPushEstimator(
            alpha=self.alpha,
            reject_radius_m=self.reject_radius_m,
            correction=self.correction,
            sample_count=self.sample_count,
            noise_ema_m=self.noise_ema_m,
        )

    def observed(self, increment: ToolPushCorrection) -> tuple[ToolPushEstimator, bool]:
        """誊写式追加一次残差修正；首样本全量建立基准，后续按 alpha 积分。

        入账前先过自适应幅值门（issue #547）：超硬拒收半径 = 事故残差，拒收并作废
        待定链；超软门 = 孤立尖峰拒收，连续同向超门累计满 REGIME_SHIFT_STREAK 条判
        范式迁移（真实误差台阶），均值全量追加——污染进不来、真台阶学得动。
        """
        magnitude = increment.magnitude_m()
        if magnitude > self.reject_radius_m:
            return self._clear_streak(), False
        if magnitude <= self._gate_threshold_m():
            scale = 1.0 if self.sample_count == 0 else self.alpha
            noise = (
                magnitude
                if self.noise_ema_m is None
                else self.noise_ema_m + self.alpha * (magnitude - self.noise_ema_m)
            )
            return (
                ToolPushEstimator(
                    alpha=self.alpha,
                    reject_radius_m=self.reject_radius_m,
                    correction=self.correction.plus_scaled(increment, scale),
                    sample_count=self.sample_count + 1,
                    noise_ema_m=noise,
                ),
                True,
            )
        # 软门拒收：方向一致才累计待定链（与链均值的夹角 ≤45°）
        consistent = False
        if self.outlier_streak > 0:
            dot = self.outlier_sum_forward_m * increment.forward_m + self.outlier_sum_left_m * increment.left_m
            norm = math.hypot(self.outlier_sum_forward_m, self.outlier_sum_left_m) * magnitude
            consistent = norm > 0.0 and dot / norm >= _REGIME_DIRECTION_COS_MIN
        streak = self.outlier_streak + 1 if consistent else 1
        sum_forward = self.outlier_sum_forward_m + increment.forward_m if consistent else increment.forward_m
        sum_left = self.outlier_sum_left_m + increment.left_m if consistent else increment.left_m
        if streak >= REGIME_SHIFT_STREAK:
            mean = ToolPushCorrection(forward_m=sum_forward / streak, left_m=sum_left / streak)
            return (
                ToolPushEstimator(
                    alpha=self.alpha,
                    reject_radius_m=self.reject_radius_m,
                    correction=self.correction.plus_scaled(mean, 1.0),
                    sample_count=self.sample_count + streak,
                    noise_ema_m=mean.magnitude_m() if self.noise_ema_m is None else self.noise_ema_m,
                ),
                True,
            )
        return (
            ToolPushEstimator(
                alpha=self.alpha,
                reject_radius_m=self.reject_radius_m,
                correction=self.correction,
                sample_count=self.sample_count,
                noise_ema_m=self.noise_ema_m,
                outlier_streak=streak,
                outlier_sum_forward_m=sum_forward,
                outlier_sum_left_m=sum_left,
            ),
            False,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "alpha": self.alpha,
            "reject_radius_m": self.reject_radius_m,
            "correction": self.correction.to_dict(),
            "sample_count": self.sample_count,
            "noise_ema_m": self.noise_ema_m,
            "outlier_streak": self.outlier_streak,
            "outlier_sum_forward_m": self.outlier_sum_forward_m,
            "outlier_sum_left_m": self.outlier_sum_left_m,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolPushEstimator:
        noise = data.get("noise_ema_m")
        return cls(
            alpha=float(data.get("alpha", 0.5)),
            reject_radius_m=float(data.get("reject_radius_m", 0.02)),
            correction=ToolPushCorrection.from_dict(data.get("correction", {"forward_m": 0.0, "left_m": 0.0})),
            sample_count=int(data.get("sample_count", 0)),
            noise_ema_m=None if noise is None else float(noise),
            outlier_streak=int(data.get("outlier_streak", 0)),
            outlier_sum_forward_m=float(data.get("outlier_sum_forward_m", 0.0)),
            outlier_sum_left_m=float(data.get("outlier_sum_left_m", 0.0)),
        )


@dataclass(frozen=True)
class SharedYawEstimator:
    """单层共享 yaw 积分估计器（issue #331，ADR 0013）：跨托盘共享的块-框相对角残差。

    yaw 残差定义已减当次现测槽框角，槽固有角偏进不了残差；槽间固有偏差实测低于
    噪声地板（issue #142），逐槽学习等于拟合噪声，故全系统只保留这一个共享估计量。
    更新语义与旧双层一致：首样本全量建立基准，后续按 alpha 积分（alpha 同为遗忘率）。
    """

    alpha: float = 0.5
    yaw_deg: float = 0.0
    sample_count: int = 0

    def __post_init__(self) -> None:
        if not 0.0 < self.alpha <= 1.0:
            raise ValueError("共享 yaw 学习率必须在 (0, 1] 内")
        if not math.isfinite(self.yaw_deg):
            raise ValueError("共享 yaw 必须是有限数")
        if self.sample_count < 0:
            raise ValueError("共享 yaw 样本数不能为负数")

    def observed(self, sample_yaw_deg: float) -> SharedYawEstimator:
        """追加一次 yaw 残差修正增量（喂「残差负值」）；首样本全量，后续按 alpha 积分。"""
        scale = 1.0 if self.sample_count == 0 else self.alpha
        return SharedYawEstimator(
            alpha=self.alpha,
            yaw_deg=wrap_yaw_deviation_deg(self.yaw_deg + scale * sample_yaw_deg),
            sample_count=self.sample_count + 1,
        )

    def to_dict(self) -> dict[str, Any]:
        return {"alpha": self.alpha, "yaw_deg": self.yaw_deg, "sample_count": self.sample_count}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SharedYawEstimator:
        return cls(
            alpha=float(data.get("alpha", 0.5)),
            yaw_deg=float(data.get("yaw_deg", 0.0)),
            sample_count=int(data.get("sample_count", 0)),
        )


def apply_world_compensation(pose: RobotPose, *, dx_m: float, dy_m: float, yaw_deg: float) -> RobotPose:
    """世界系补偿直接施加到放置位姿（issue #272）：与视觉复检测量同系施加。

    - 平移：位置直接加 (dx, dy, 0)（视觉测的是世界系偏差，无需帧变换）；
    - yaw：姿态四元数左乘绕世界 z 的旋转，q' = Rz(γ) ⊗ q。
      视觉角度与机器人 yaw 同为世界系逆时针正（robot/placement_math.py PickTarget 契约），
      左乘后施加方向与测量符号一致；Rz(γ)ẑ=ẑ 在世界系同样成立，垂直性校准不被破坏。

    历史教训（issue #272，2026-08-07 上机实锤）：旧实现 derive_compensation 把 yaw 做
    法兰局部最右乘 Rz(γ)（q' = q ⊗ Rz(γ)）——放置姿态下吸盘朝下、法兰 z 与世界 z
    反平行，局部 +γ 等于世界系 −γ，施加方向与测量相反，学习闭环形成正反馈
    （残差被放大而非抵消，yaw 补偿每轮约 −1° 单调发散）。平移未受影响是因为
    旧实现经逆四元数做了正确的帧映射。
    """
    quaternion = quaternion_multiply(_yaw_quaternion(math.radians(yaw_deg)), pose.quaternion)
    return RobotPose(
        x=pose.x + dx_m,
        y=pose.y + dy_m,
        z=pose.z,
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


@dataclass(frozen=True)
class CompensationDeviation:
    """补偿状态量：世界系 XY（米）+ yaw（度，[-45°, 45°)）。

    当前生产用途只剩板 yaw 偏移的携带形态（`ExperienceState.board_yaw_deviation`）；
    学习 yaw 由 `SharedYawEstimator`、工具 XY 由 `ToolPushCorrection` 各自持有（ADR 0013）。
    """

    dx_m: float = 0.0
    dy_m: float = 0.0
    yaw_deg: float = 0.0

    def __add__(self, other: CompensationDeviation) -> CompensationDeviation:
        return CompensationDeviation(
            dx_m=self.dx_m + other.dx_m,
            dy_m=self.dy_m + other.dy_m,
            yaw_deg=wrap_yaw_deviation_deg(self.yaw_deg + other.yaw_deg),
        )

    def __sub__(self, other: CompensationDeviation) -> CompensationDeviation:
        return CompensationDeviation(
            dx_m=self.dx_m - other.dx_m,
            dy_m=self.dy_m - other.dy_m,
            yaw_deg=wrap_yaw_deviation_deg(self.yaw_deg - other.yaw_deg),
        )

    def magnitude_m(self) -> float:
        return math.hypot(self.dx_m, self.dy_m)

    def to_rigid_correction(self) -> RigidCorrection:
        if self.dx_m == 0.0 and self.dy_m == 0.0 and self.yaw_deg == 0.0:
            return RigidCorrection()
        return RigidCorrection(
            translation=(self.dx_m, self.dy_m, 0.0),
            quaternion=_yaw_quaternion(math.radians(self.yaw_deg)),
        )

    def to_dict(self) -> dict[str, float]:
        return {"dx_m": self.dx_m, "dy_m": self.dy_m, "yaw_deg": self.yaw_deg}

    @classmethod
    def from_dict(cls, data: dict) -> CompensationDeviation:
        return cls(dx_m=float(data["dx_m"]), dy_m=float(data["dy_m"]), yaw_deg=float(data["yaw_deg"]))


def rotate_xy_deg(x: float, y: float, rotation_deg: float) -> tuple[float, float]:
    """世界系二维点绕原点旋转（度，逆时针正）。板位姿跟随的唯一旋转原语（issue #273）。"""
    theta = math.radians(rotation_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    return (x * cos_t - y * sin_t, x * sin_t + y * cos_t)


def _yaw_quaternion(yaw_rad: float) -> tuple[float, float, float, float]:
    half = yaw_rad / 2.0
    return (math.cos(half), 0.0, 0.0, math.sin(half))


def grip_angle_regression(samples: list[dict[str, Any]]) -> dict[str, Any] | None:
    """落点偏差 vs 抓取角回归（issue #268）：吸盘带载偏心/推挤的零成本测量通道。

    模型：偏差向量 = 常量 + R(±θ_pick)·v（v = 随法兰旋转的带载偏置）。
    按轴对 [1, cosθ, sinθ] 做最小二乘（窄跨度下 cosθ 均值非零，直接去均值会把
    旋转信号吃进常量项）；幅值 = 两轴旋转系数能量的均方根，旋向由符号关系自然体现。
    样本不足或抓取角跨度不够时返回 sufficient=False——诚实声明，不勉强拟合。
    """
    points = [
        (math.radians(sample["pick_angle_deg"]), sample["deviation"]["dx_mm"], sample["deviation"]["dy_mm"])
        for sample in samples
        if sample.get("status") == "ok" and "deviation" in sample and sample.get("pick_angle_deg") is not None
    ]
    n = len(points)
    if n == 0:
        return None
    span = math.degrees(max(theta for theta, _, _ in points) - min(theta for theta, _, _ in points))
    if n < REGRESSION_MIN_SAMPLES or span < REGRESSION_MIN_SPAN_DEG:
        return {"sufficient": False, "n": n, "span_deg": span}
    thetas = np.array([theta for theta, _, _ in points])
    observed = np.array([[dx, dy] for _, dx, dy in points])
    basis = np.column_stack([np.ones(n), np.cos(thetas), np.sin(thetas)])
    coeffs, _residuals, *_ = np.linalg.lstsq(basis, observed, rcond=None)
    fitted = basis @ coeffs
    baseline = float(np.mean(np.sum((observed - observed.mean(axis=0)) ** 2, axis=1)))
    residual = float(np.mean(np.sum((observed - fitted) ** 2, axis=1)))
    # 两轴旋转系数 (a,b)/(d,e) 能量的均方根 = 旋转偏置幅值
    rotating_energy = float(np.sum(coeffs[1:, :] ** 2)) / 2.0
    amplitude = math.sqrt(rotating_energy)
    return {
        "sufficient": True,
        "n": n,
        "span_deg": span,
        "amplitude_mm": amplitude,
        "baseline_mm": math.sqrt(baseline),
        "residual_mm": math.sqrt(residual),
        "significant": amplitude >= REGRESSION_SIGNIFICANCE_MM and residual <= 0.5 * baseline,
    }


__all__ = [
    "REGRESSION_MIN_SAMPLES",
    "REGRESSION_MIN_SPAN_DEG",
    "REGRESSION_SIGNIFICANCE_MM",
    "CompensationDeviation",
    "PlaceHeadingFrame",
    "SharedYawEstimator",
    "ToolPushCorrection",
    "ToolPushEstimator",
    "apply_world_compensation",
    "frame_yaw_error_deg",
    "grip_angle_regression",
    "transport_rotation_deg",
]
