"""放置自动补偿校正：双层递推经验、复检偏差 → 修正推导、三层串联合成（issue #265）。

与六自由度放置校正（placement.py）的关系：
- 六自由度校正产出 ΔT_mean（人工点动样本均值），管"示教时刻的系统误差"；
- 本模块产出 ΔC_A（全局）与 ΔC_B（按托盘残差），管"校正后残余 + 之后的漂移"；
- 最终放置位姿 = T_raw ∘ ΔT_mean ∘ ΔC_A ∘ ΔC_B(目标托盘)，全部复用 RigidCorrection 串联。

观测边界（2D 视觉复检）：XY 与 yaw 可测，Z/roll/pitch 恒等——
yaw 参考系是抓取角（执行端引入的块旋转），放置原始 yaw 永不跟随托盘检测角。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from embodied_agent.calibration.placement import (
    RigidCorrection,
    _quaternion_inverse,
    _rotate_vector,
    apply_correction,
)
from embodied_agent.robot.pose import RobotPose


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


def yaw_error_deg(*, recheck_angle_deg: float, pick_angle_deg: float) -> float:
    """执行端引入的块旋转 = 复检块角 − 抓取角（mod 90 折叠）。

    参考系是抓取角而非指令放置 yaw：块原始朝向逐块不同、指令 yaw 是固定常数，
    唯一不变的物理量是抓取瞬间的块朝向（place-verify yaw_diff 同口径）。
    """
    return wrap_yaw_deviation_deg(recheck_angle_deg - pick_angle_deg)


def derive_compensation(raw_pose: RobotPose, *, dx_m: float, dy_m: float, yaw_deg: float) -> RigidCorrection:
    """复检偏差（世界系 XY + yaw）→ 法兰局部系修正。

    世界系平移经 raw 姿态逆变入法兰系（relative_correction 同机制）；
    yaw 为最右乘纯 z 旋转——Rz(γ)ẑ=ẑ，吸盘轴向不变，垂直性校准不被破坏；
    Z/roll/pitch 不可观测，恒等。
    """
    inverse = _quaternion_inverse(raw_pose.quaternion)
    translation = _rotate_vector(inverse, (dx_m, dy_m, 0.0))
    yaw_quaternion = _yaw_quaternion(math.radians(yaw_deg))
    return RigidCorrection(translation=translation, quaternion=yaw_quaternion)


def compose_place_corrections(
    raw_pose: RobotPose,
    mean_correction: RigidCorrection,
    global_correction: RigidCorrection | None,
    tray_correction: RigidCorrection | None,
) -> RobotPose:
    """三层串联合成：T_raw ∘ ΔT_mean ∘ ΔC_A ∘ ΔC_B。None 层按单位修正处理。"""
    pose = apply_correction(raw_pose, mean_correction)
    for correction in (global_correction, tray_correction):
        if correction is not None:
            pose = apply_correction(pose, correction)
    return pose


@dataclass(frozen=True)
class CompensationDeviation:
    """双层经验内部的状态量：世界系 XY 平移（米）+ yaw（度，[-45°, 45°)）。"""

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


@dataclass
class CompensationEstimator:
    """双层递推经验：按托盘 EMA 存总偏置，全局层派生为各托盘估计的均值。

    每个托盘的总偏置用指数加权递推均值跟踪（新样本权重 alpha，兼有遗忘/
    漂移适应）；全局层 = 现有托盘估计的算术均值（消去槽位差异后的共同项），
    托盘层 = 托盘估计 − 全局（扣除全局后的残差）。分解为派生量，交错观测
    下收敛无偏；两层展示/启停独立，合成时 combined = 全局 + 托盘残差。
    异常样本（偏差模超拒收半径）不入经验。
    """

    tray_alpha: float = 0.5
    reject_radius_m: float = 0.02
    _trays: dict[str, CompensationDeviation] = field(default_factory=dict, repr=False)

    def observe(self, tray_key: str, measured: CompensationDeviation) -> bool:
        """纳入一次复检偏差；超拒收半径返回 False 且不改变经验。"""
        if measured.magnitude_m() > self.reject_radius_m:
            return False
        normalized = CompensationDeviation(
            dx_m=measured.dx_m, dy_m=measured.dy_m, yaw_deg=wrap_yaw_deviation_deg(measured.yaw_deg)
        )
        current = self._trays.get(tray_key)
        if current is None:
            self._trays[tray_key] = normalized
        else:
            innovation = normalized - current
            self._trays[tray_key] = CompensationDeviation(
                dx_m=current.dx_m + self.tray_alpha * innovation.dx_m,
                dy_m=current.dy_m + self.tray_alpha * innovation.dy_m,
                yaw_deg=wrap_yaw_deviation_deg(current.yaw_deg + self.tray_alpha * innovation.yaw_deg),
            )
        return True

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


__all__ = [
    "CompensationDeviation",
    "CompensationEstimator",
    "compose_place_corrections",
    "derive_compensation",
    "wrap_yaw_deviation_deg",
    "yaw_error_deg",
]
