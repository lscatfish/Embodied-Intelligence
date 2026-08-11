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

from embodied_agent.calibration.placement import (
    RigidCorrection,
    _quaternion_multiply,
    _rotate_vector,
)
from embodied_agent.robot.pose import RobotPose

# 抓取角耦合回归（issue #268）：样本量/角度跨度门槛与显著性判据
REGRESSION_MIN_SAMPLES = 6
REGRESSION_MIN_SPAN_DEG = 30.0
REGRESSION_SIGNIFICANCE_MM = 0.3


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
        tool_x_world = _rotate_vector(quaternion, (1.0, 0.0, 0.0))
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
    """单一工具推压向量的积分估计器；所有托盘与世界位置共享。"""

    alpha: float = 0.5
    reject_radius_m: float = 0.02
    correction: ToolPushCorrection = field(default_factory=ToolPushCorrection)
    sample_count: int = 0

    def __post_init__(self) -> None:
        if not 0.0 < self.alpha <= 1.0:
            raise ValueError("工具推压学习率必须在 (0, 1] 内")
        if not math.isfinite(self.reject_radius_m) or self.reject_radius_m <= 0.0:
            raise ValueError("工具推压拒收半径必须是正有限数")
        if self.sample_count < 0:
            raise ValueError("工具推压样本数不能为负数")

    def observed(self, increment: ToolPushCorrection) -> tuple[ToolPushEstimator, bool]:
        """誊写式追加一次残差修正；首样本全量建立基准，后续按 alpha 积分。"""
        if increment.magnitude_m() > self.reject_radius_m:
            return self, False
        scale = 1.0 if self.sample_count == 0 else self.alpha
        return (
            ToolPushEstimator(
                alpha=self.alpha,
                reject_radius_m=self.reject_radius_m,
                correction=self.correction.plus_scaled(increment, scale),
                sample_count=self.sample_count + 1,
            ),
            True,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "alpha": self.alpha,
            "reject_radius_m": self.reject_radius_m,
            "correction": self.correction.to_dict(),
            "sample_count": self.sample_count,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolPushEstimator:
        return cls(
            alpha=float(data.get("alpha", 0.5)),
            reject_radius_m=float(data.get("reject_radius_m", 0.02)),
            correction=ToolPushCorrection.from_dict(data.get("correction", {"forward_m": 0.0, "left_m": 0.0})),
            sample_count=int(data.get("sample_count", 0)),
        )


def apply_world_compensation(pose: RobotPose, *, dx_m: float, dy_m: float, yaw_deg: float) -> RobotPose:
    """世界系补偿直接施加到放置位姿（issue #272）：与视觉复检测量同系施加。

    - 平移：位置直接加 (dx, dy, 0)（视觉测的是世界系偏差，无需帧变换）；
    - yaw：姿态四元数左乘绕世界 z 的旋转，q' = Rz(γ) ⊗ q。
      视觉角度与机器人 yaw 同为世界系逆时针正（robot/pose.py PickTarget 契约），
      左乘后施加方向与测量符号一致；Rz(γ)ẑ=ẑ 在世界系同样成立，垂直性校准不被破坏。

    历史教训（issue #272，2026-08-07 上机实锤）：旧实现 derive_compensation 把 yaw 做
    法兰局部最右乘 Rz(γ)（q' = q ⊗ Rz(γ)）——放置姿态下吸盘朝下、法兰 z 与世界 z
    反平行，局部 +γ 等于世界系 −γ，施加方向与测量相反，学习闭环形成正反馈
    （残差被放大而非抵消，yaw 补偿每轮约 −1° 单调发散）。平移未受影响是因为
    旧实现经逆四元数做了正确的帧映射。
    """
    quaternion = _quaternion_multiply(_yaw_quaternion(math.radians(yaw_deg)), pose.quaternion)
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
    """补偿状态量：legacy 世界系 XY（米）+ yaw（度，[-45°, 45°)）。

    v5 生产路径只把此值对象的 yaw 分量交给 `CompensationEstimator`；XY 由
    `ToolPushCorrection` 独立持有，避免把工具误差再次按托盘拆分。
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


_ZERO = CompensationDeviation()


def rotate_xy_deg(x: float, y: float, rotation_deg: float) -> tuple[float, float]:
    """世界系二维点绕原点旋转（度，逆时针正）。板位姿跟随的唯一旋转原语（issue #273）。"""
    theta = math.radians(rotation_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    return (x * cos_t - y * sin_t, x * sin_t + y * cos_t)


def rotate_deviation(deviation: CompensationDeviation, rotation_deg: float) -> CompensationDeviation:
    """板绑定跟随（issue #273，ADR 0011）：XY 残差向量按真实 Δθ 旋转（不折叠）；yaw 不变。

    yaw 分量是块-框相对角，天然板绑定（框随板转，相对关系不变），不随 M 调整。
    """
    dx, dy = rotate_xy_deg(deviation.dx_m, deviation.dy_m, rotation_deg)
    return CompensationDeviation(dx_m=dx, dy_m=dy, yaw_deg=deviation.yaw_deg)


@dataclass
class CompensationEstimator:
    """legacy 双层递推经验：按托盘积分式递推存总偏置，全局层派生为各托盘估计的均值。

    学习喂入的是「残差负值」= 当前补偿施加后**还应追加的修正增量**（不是总补偿的
    绝对读数——复检残差是补偿已生效后的剩余误差）。更新按增量积分
    ``est += alpha · delta``（issue #272）：闭环无静差，真收敛到偏置负值；
    alpha 同时是遗忘率——旧观测影响按 (1-alpha)^n 指数衰减，天然适应漂移。
    旧实现把增量当绝对读数做 EMA（est += alpha·(delta − est)），闭环稳态只剩
    一半偏置（est* = −bias/2），验证验收永远过不了线。
    全局层 = 现有托盘估计的算术均值（消去槽位差异后的共同项），托盘层 = 托盘估计
    − 全局（扣除全局后的残差）。分解为派生量，交错观测下收敛无偏；两层展示/启停
    独立，合成时 combined = 全局 + 托盘残差。异常样本（残差模超拒收半径）不入经验。
    v5 生产调用把 XY 置零，仅复用其 yaw 层；工具 XY 由 `ToolPushEstimator` 统一估计。
    """

    tray_alpha: float = 0.5
    reject_radius_m: float = 0.02
    _trays: dict[str, CompensationDeviation] = field(default_factory=dict, repr=False)

    def observed(
        self, tray_key: str, measured: CompensationDeviation, *, yaw_measured: bool = True
    ) -> tuple[CompensationEstimator, bool]:
        """誊写式入账（issue #308）：返回（新估计器, 是否收下），本实例一个字不动。

        残差模超拒收半径时原样返回自身与 False。全系统不存在涂改已生效账的操作——
        学习只能领新账，由 CompensationExperience 持久化成功后一次性发布。

        yaw_measured=False（框角缺失/读数不可信）时只积分 XY，yaw 通道保持既有估计。
        """
        if measured.magnitude_m() > self.reject_radius_m:
            return self, False
        normalized = CompensationDeviation(
            dx_m=measured.dx_m, dy_m=measured.dy_m, yaw_deg=wrap_yaw_deviation_deg(measured.yaw_deg)
        )
        trays = dict(self._trays)
        current = trays.get(tray_key)
        if current is None:
            trays[tray_key] = (
                normalized if yaw_measured else CompensationDeviation(dx_m=normalized.dx_m, dy_m=normalized.dy_m)
            )
        else:
            trays[tray_key] = CompensationDeviation(
                dx_m=current.dx_m + self.tray_alpha * normalized.dx_m,
                dy_m=current.dy_m + self.tray_alpha * normalized.dy_m,
                yaw_deg=(
                    wrap_yaw_deviation_deg(current.yaw_deg + self.tray_alpha * normalized.yaw_deg)
                    if yaw_measured
                    else current.yaw_deg
                ),
            )
        estimator = CompensationEstimator(tray_alpha=self.tray_alpha, reject_radius_m=self.reject_radius_m)
        estimator._trays = trays
        return estimator, True

    def global_deviation(self) -> CompensationDeviation:
        if not self._trays:
            return _ZERO
        count = len(self._trays)
        return CompensationDeviation(
            dx_m=sum(deviation.dx_m for deviation in self._trays.values()) / count,
            dy_m=sum(deviation.dy_m for deviation in self._trays.values()) / count,
            yaw_deg=wrap_yaw_deviation_deg(sum(deviation.yaw_deg for deviation in self._trays.values()) / count),
        )

    def tray_deviation(self, tray_key: str) -> CompensationDeviation:
        """托盘残差层：该托盘估计扣除全局后的剩余。无数据返回零。"""
        total = self._trays.get(tray_key)
        if total is None:
            return _ZERO
        return total - self.global_deviation()

    def combined(self, tray_key: str) -> CompensationDeviation:
        """全局 + 托盘残差 = 该托盘的最终补偿量（等价于该托盘的总偏置估计）。"""
        return self._trays.get(tray_key, _ZERO)

    def rotated(self, rotation_deg: float) -> CompensationEstimator:
        """legacy 板绑定 API：全部托盘世界系估计按真实 Δθ 旋转，返回新实例。

        v5 生产板跟随不调用此方法；工具推压向量必须留在其自身朝向系。
        """
        estimator = CompensationEstimator(tray_alpha=self.tray_alpha, reject_radius_m=self.reject_radius_m)
        estimator._trays = {key: rotate_deviation(deviation, rotation_deg) for key, deviation in self._trays.items()}
        return estimator

    def to_dict(self) -> dict:
        return {
            "tray_alpha": self.tray_alpha,
            "reject_radius_m": self.reject_radius_m,
            "trays": {key: deviation.to_dict() for key, deviation in self._trays.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> CompensationEstimator:
        estimator = cls(
            tray_alpha=float(data.get("tray_alpha", 0.5)),
            reject_radius_m=float(data.get("reject_radius_m", 0.02)),
        )
        estimator._trays = {key: CompensationDeviation.from_dict(entry) for key, entry in data.get("trays", {}).items()}
        return estimator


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
    "CompensationEstimator",
    "PlaceHeadingFrame",
    "ToolPushCorrection",
    "ToolPushEstimator",
    "apply_world_compensation",
    "frame_yaw_error_deg",
    "grip_angle_regression",
    "transport_rotation_deg",
    "wrap_yaw_deviation_deg",
]
