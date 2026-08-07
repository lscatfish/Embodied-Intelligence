"""托盘整板位姿估计（issue #273，ADR 0011）。

纯函数域：观测六槽 constellation + 锚点 constellation → 整板刚体变换 M（平移 + 旋转，无缩放）。
六槽颜色互异，观测与锚点的对应关系天然无歧义；特征不足或几何矛盾时诚实声明
不可重建（返回 None），不勉强估计（#268「数据不足诚实声明」原则）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping

from embodied_agent.calibration.compensation import rotate_xy_deg, wrap_yaw_deviation_deg

# 离群槽剔除阈值（米）：槽位检测噪声 ~1mm 量级，残留块误识别偏差 89mm 实锤；取两者之间
_INLIER_THRESHOLD_M = 0.02
# 框角交叉验证容差（度）：constellation 旋转（mod 90 后）与框角集体跳变超过它 = 刚体不可能
_FRAME_CROSSCHECK_DEG = 8.0
# 框角圆均值可信下限：4θ 映射 resultant 长度低于它 = 样本离散到 90° 对称各分支
_MEAN_ANGLE_MIN_RESULTANT = 0.5


@dataclass(frozen=True)
class SlotObservation:
    """单槽观测：世界系位置（米）+ 框角（mod 90 折叠规范角，度；未建档为 None）。"""

    x_m: float
    y_m: float
    frame_angle_deg: float | None


@dataclass(frozen=True)
class BoardTransform:
    """整板刚体变换：观测相对锚点的平移（米）+ 真实旋转（度，不折叠）+ 置信证据。"""

    dx_m: float
    dy_m: float
    rotation_deg: float
    inlier_count: int
    rms_residual_m: float

    def apply_point(self, x_m: float, y_m: float) -> tuple[float, float]:
        """把锚点系点变换到观测系。"""
        rx, ry = rotate_xy_deg(x_m, y_m, self.rotation_deg)
        return (rx + self.dx_m, ry + self.dy_m)


def _fit_similarity(pairs: list[tuple[SlotObservation, SlotObservation]]) -> tuple[float, float, float]:
    """最小二乘二维相似变换（平移 + 旋转，无缩放）。pairs = (anchor, observed)。"""
    anchor_cx = sum(pair[0].x_m for pair in pairs) / len(pairs)
    anchor_cy = sum(pair[0].y_m for pair in pairs) / len(pairs)
    obs_cx = sum(pair[1].x_m for pair in pairs) / len(pairs)
    obs_cy = sum(pair[1].y_m for pair in pairs) / len(pairs)
    cross = 0.0
    dot = 0.0
    for anchor, observed in pairs:
        ax, ay = anchor.x_m - anchor_cx, anchor.y_m - anchor_cy
        ox, oy = observed.x_m - obs_cx, observed.y_m - obs_cy
        cross += ax * oy - ay * ox
        dot += ax * ox + ay * oy
    theta = math.atan2(cross, dot)
    rotation_deg = math.degrees(theta)
    rcx, rcy = rotate_xy_deg(anchor_cx, anchor_cy, rotation_deg)
    return obs_cx - rcx, obs_cy - rcy, rotation_deg


def _residuals(
    pairs: list[tuple[SlotObservation, SlotObservation]], transform: tuple[float, float, float]
) -> list[float]:
    applied = BoardTransform(
        dx_m=transform[0], dy_m=transform[1], rotation_deg=transform[2], inlier_count=0, rms_residual_m=0.0
    )
    result = []
    for anchor, observed in pairs:
        x, y = applied.apply_point(anchor.x_m, anchor.y_m)
        result.append(math.hypot(x - observed.x_m, y - observed.y_m))
    return result


def estimate_board_transform(
    *,
    observed: Mapping[str, SlotObservation],
    anchor: Mapping[str, SlotObservation],
    min_inliers: int = 3,
) -> BoardTransform | None:
    """估计整板刚体变换；特征不足/几何矛盾返回 None（诚实声明不可重建）。

    对应关系由槽位颜色天然给出。离群槽（如残留块误识别，偏差远超检测噪声）
    剔除一轮后重拟合；最终 inlier 不足 min_inliers 视为不可重建。
    框角交叉验证：constellation 旋转（mod 90）与框角集体跳变矛盾 = 刚体不可能，
    判定检测伪影，返回 None。
    """
    keys = [key for key in observed if key in anchor]
    if len(keys) < min_inliers:
        return None
    total_matched = len(keys)
    pairs = [(anchor[key], observed[key]) for key in keys]

    # 逐轮剔除最差残差重拟合（贪心稳健估计）：误识别离群槽（残留块 89mm 实锤）
    # 会污染整体最小二乘，单轮阈值剔除会被摊薄的残差漏掉；几何真矛盾时
    # 每轮剔除都无法收敛，最终 inlier 不足 → 诚实声明。
    while True:
        transform = _fit_similarity(pairs)
        residuals = _residuals(pairs, transform)
        worst = max(range(len(pairs)), key=lambda index: residuals[index])
        if residuals[worst] <= _INLIER_THRESHOLD_M:
            break
        if len(pairs) <= min_inliers:
            return None
        pairs = [pair for index, pair in enumerate(pairs) if index != worst]
    # 刚性板的有效估计必须解释过半观测：对半分裂（如 3 槽动 3 槽不动）时
    # 贪心会退化为只拟合一簇，多数原则把这种情况挡在跟随之外
    if len(pairs) * 2 <= total_matched and len(pairs) < total_matched:
        return None

    rotation_deg = transform[2]
    # 框角交叉验证只在双侧都有建档角度的槽位对上进行；无角度对时跳过（位置几何已裁决）
    angle_deltas = [
        wrap_yaw_deviation_deg(observed.frame_angle_deg - anchor.frame_angle_deg)
        for anchor, observed in pairs
        if anchor.frame_angle_deg is not None and observed.frame_angle_deg is not None
    ]
    if angle_deltas:
        frame_delta = mean_frame_angle_deg(angle_deltas)
        if frame_delta is None:
            return None
        if abs(wrap_yaw_deviation_deg(rotation_deg - frame_delta)) > _FRAME_CROSSCHECK_DEG:
            return None

    rms = math.sqrt(sum(residual**2 for residual in residuals) / len(residuals))
    return BoardTransform(
        dx_m=transform[0],
        dy_m=transform[1],
        rotation_deg=rotation_deg,
        inlier_count=len(pairs),
        rms_residual_m=rms,
    )


def mean_frame_angle_deg(angles: list[float]) -> float | None:
    """mod 90 折叠框角的圆均值（4θ 映射，90° 周期）；样本离散到对称各分支时返回 None。"""
    if not angles:
        return None
    sin_sum = sum(math.sin(math.radians(4.0 * angle)) for angle in angles)
    cos_sum = sum(math.cos(math.radians(4.0 * angle)) for angle in angles)
    resultant = math.hypot(sin_sum, cos_sum) / len(angles)
    if resultant < _MEAN_ANGLE_MIN_RESULTANT:
        return None
    return wrap_yaw_deviation_deg(math.degrees(math.atan2(sin_sum, cos_sum)) / 4.0)


__all__ = ["BoardTransform", "SlotObservation", "estimate_board_transform", "mean_frame_angle_deg"]
