# SPDX-License-Identifier: Apache-2.0
"""托盘整板位姿估计（issue #273，ADR 0011）。

纯函数域：观测六槽 constellation + 锚点 constellation → 整板刚体变换 M（平移 + 旋转，无缩放）。
六槽颜色互异，观测与锚点的对应关系天然无歧义；特征不足或几何矛盾时诚实声明
不可重建（返回 None），不勉强估计（#268「数据不足诚实声明」原则）。

施加器（issue #388，母 issue #368 收编）：BoardTransform 施加语义的唯一实现地——
点集/点列表随 M 变换（apply_points/apply_point_list）、框角集按真实 Δθ 叠加后
mod 90 折叠（apply_frame_angles）、单槽观测传播（apply_slot，未建档框角保持 None）。
全部纯函数方法、无 I/O、键语义无关；观测优先合并与累计转角不折叠等决策归调用方。
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Mapping, TypeVar

from robot_protocol.compensation_math import rotate_xy_deg
from robot_protocol.placement_math import mean_frame_angle_deg, wrap_yaw_deviation_deg

# 离群槽剔除阈值（米）：槽位检测噪声 ~1mm 量级，残留块误识别偏差 89mm 实锤；取两者之间
_INLIER_THRESHOLD_M = 0.02
# 框角交叉验证容差（度）：constellation 旋转（mod 90 后）与框角集体跳变超过它 = 刚体不可能
_FRAME_CROSSCHECK_DEG = 8.0

# 施加器键类型：键语义无关（中文内部键/英文槽键都是调用方的事），原样保留
_KeyT = TypeVar("_KeyT")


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

    # ─── 施加器（issue #388 单点化）：M 的施加语义只在这里实现 ───

    def apply_points(self, points: Mapping[_KeyT, tuple[float, float]]) -> dict[_KeyT, tuple[float, float]]:
        """点集随 M 变换：键原样保留（键语义无关），值逐点施加；空集返回空 dict。"""
        return {key: self.apply_point(x_m, y_m) for key, (x_m, y_m) in points.items()}

    def apply_point_list(self, points: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
        """点列表随 M 变换（如已放置块的同色排除圆心，ADR 0013「排除集随 M 变换」）。"""
        return [self.apply_point(x_m, y_m) for x_m, y_m in points]

    def apply_frame_angles(self, angles: Mapping[_KeyT, float]) -> dict[_KeyT, float]:
        """框角集按真实 Δθ 叠加后 mod 90 折叠（§2 角度约定；无框角集时返回空 dict）。"""
        return {key: wrap_yaw_deviation_deg(angle + self.rotation_deg) for key, angle in angles.items()}

    def apply_slot(self, slot: SlotObservation) -> SlotObservation:
        """单槽观测随 M 传播：位置施加 + 框角折叠；未建档框角（None）保持 None。"""
        x_m, y_m = self.apply_point(slot.x_m, slot.y_m)
        angle = (
            None if slot.frame_angle_deg is None else wrap_yaw_deviation_deg(slot.frame_angle_deg + self.rotation_deg)
        )
        return SlotObservation(x_m=x_m, y_m=y_m, frame_angle_deg=angle)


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


def relative_transform(current: BoardTransform, base: BoardTransform) -> BoardTransform:
    """同一锚点系下两个变换的相对变换 M = current ∘ base⁻¹（板移动事件专用单点数学）。

    M 满足 current(p) = M(base(p))：把 base 系点变换到 current 系。解析式由相似
    变换复合导出——R(θ_m)(R(θ_b)p + t_b) + t_m = R(θ_c)p + t_c 对任意 p 成立 ⇔
    θ_m = θ_c − θ_b、t_m = t_c − R(θ_m)t_b（旋转复合后平移）。θ_m 归一化到
    [-180°, 180°)（atan2 表示的变换差可能在边界外表示成 ±360° 等价角，未归一化
    会让显著性检验把 2° 误读成 358°）。inlier_count/rms_residual_m 取 current 的
    证据（相对变换自身不产生新拟合证据）。施加器语义归本模块单点，禁止在
    agent 侧复制（#1380）。
    """
    rotation_deg = (current.rotation_deg - base.rotation_deg + 180.0) % 360.0 - 180.0
    base_rx, base_ry = rotate_xy_deg(base.dx_m, base.dy_m, rotation_deg)
    return BoardTransform(
        dx_m=current.dx_m - base_rx,
        dy_m=current.dy_m - base_ry,
        rotation_deg=rotation_deg,
        inlier_count=current.inlier_count,
        rms_residual_m=current.rms_residual_m,
    )


def compose(transform: BoardTransform, base: BoardTransform) -> BoardTransform:
    """前复合 M_total = transform ∘ base（先施加 base 再施加 transform）。

    M_total 满足 M_total(p) = transform(base(p))：把 base 系点再经 transform
    变换。解析式由相似变换复合导出——旋转角叠加（rotation_t + rotation_b）
    归一到 [-180°, 180°)（与 relative_transform 同口径：等价角在边界外会让
    后续显著性检验/相对变换误读）；平移 = ``transform.apply_point`` 施加于
    base 平移（旋转复合后平移）。inlier_count/rms_residual_m 取 transform
    证据（复合不产生新拟合证据）。
    """
    rotation_deg = (transform.rotation_deg + base.rotation_deg + 180.0) % 360.0 - 180.0
    dx_m, dy_m = transform.apply_point(base.dx_m, base.dy_m)
    return BoardTransform(
        dx_m=dx_m,
        dy_m=dy_m,
        rotation_deg=rotation_deg,
        inlier_count=transform.inlier_count,
        rms_residual_m=transform.rms_residual_m,
    )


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


__all__ = ["BoardTransform", "SlotObservation", "compose", "estimate_board_transform", "relative_transform"]
