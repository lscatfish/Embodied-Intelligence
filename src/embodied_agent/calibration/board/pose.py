# SPDX-License-Identifier: Apache-2.0
"""托盘整板位姿估计（issue #273，ADR 0011）。

纯函数域：观测六槽 constellation + 锚点 constellation → 整板刚体变换 M（平移 + 旋转，无缩放）。
六槽颜色互异，观测与锚点的对应关系天然无歧义；两点即唯一确定 M——两点连线
方向钉死旋转角、平移随之唯一，镜像解属反射变换（物理板只能平移+旋转，标记
点集手性使镜像不可达，issue #1889 论证）；短基线两点角度噪声不可控，拒绝。
特征不足或几何矛盾时诚实声明不可重建（返回 None），不勉强估计（#268「数据
不足诚实声明」原则）。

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
# 两点定板的最短基线（米）：旋转角由两点连线方向唯一钉死，角度噪声 ≈ √2·检测噪声/基线；
# 噪声 ~3mm、基线低于一个槽距（2026-09-21 实测托盘槽间距 ~110mm）时角度误差超 2°，
# 在 0.2m 板半径上放大到 >7mm——拒绝估计（诚实声明，宁缺毋滥）
_MIN_PAIR_BASELINE_M = 0.10

# 施加器键类型：键语义无关（中文内部键/英文槽键都是调用方的事），原样保留
_KeyT = TypeVar("_KeyT")

# 托盘槽 2×3 网格间距（米，任务书物理规格）：名义网格推断的几何基（#1948）
TRAY_SLOT_PITCH_M = 0.085

# 名义网格槽布局（托盘局部系，网格原点=板心、yaw=0）：色序即槽序
# 上排红橙黄 / 下排绿蓝紫（与任务书托盘印刷一致）
_NOMINAL_SLOT_LAYOUT: dict[str, tuple[float, float]] = {
    "T_RED": (-TRAY_SLOT_PITCH_M, 0.5 * TRAY_SLOT_PITCH_M),
    "T_ORANGE": (0.0, 0.5 * TRAY_SLOT_PITCH_M),
    "T_YELLOW": (TRAY_SLOT_PITCH_M, 0.5 * TRAY_SLOT_PITCH_M),
    "T_GREEN": (-TRAY_SLOT_PITCH_M, -0.5 * TRAY_SLOT_PITCH_M),
    "T_BLUE": (0.0, -0.5 * TRAY_SLOT_PITCH_M),
    "T_PURPLE": (TRAY_SLOT_PITCH_M, -0.5 * TRAY_SLOT_PITCH_M),
}


def nominal_tray_constellation() -> dict[str, SlotObservation]:
    """内置名义托盘网格（#1948）：六槽 2×3、色序布局如上，框角恒 0（无观测依据）。

    用途：开局建图遇同色多候选且无既有先验时（如跨局残块同色冒充槽候选），
    用已建槽观测对本网格拟合刚体变换，推断歧义槽位置做就近 hint——几何推断
    替代「跳过不建」（下游无 hint 的选择曾撞残块静默双叠）。
    """
    return {key: SlotObservation(x_m=x, y_m=y, frame_angle_deg=0.0) for key, (x, y) in _NOMINAL_SLOT_LAYOUT.items()}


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


def _fit_translation(
    pairs: list[tuple[SlotObservation, SlotObservation]], rotation_deg: float
) -> tuple[float, float, float]:
    """固定旋转下的平移最小二乘（质心差法）。pairs = (anchor, observed)。"""
    anchor_cx = sum(pair[0].x_m for pair in pairs) / len(pairs)
    anchor_cy = sum(pair[0].y_m for pair in pairs) / len(pairs)
    obs_cx = sum(pair[1].x_m for pair in pairs) / len(pairs)
    obs_cy = sum(pair[1].y_m for pair in pairs) / len(pairs)
    rcx, rcy = rotate_xy_deg(anchor_cx, anchor_cy, rotation_deg)
    return obs_cx - rcx, obs_cy - rcy, rotation_deg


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
    rotation_deg = math.degrees(math.atan2(cross, dot))
    return _fit_translation(pairs, rotation_deg)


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
    min_inliers: int = 2,
) -> BoardTransform | None:
    """估计整板刚体变换；特征不足/几何矛盾返回 None（诚实声明不可重建）。

    对应关系由槽位颜色天然给出；两个槽即唯一确定刚体变换（连线方向钉死
    旋转角，镜像解是反射、物理不可达——issue #1889 手性论证），但两点基线
    短于 ``_MIN_PAIR_BASELINE_M`` 时角度噪声不可控，拒绝。离群槽（如残留块
    误识别，偏差远超检测噪声）剔除一轮后重拟合；最终 inlier 不足
    min_inliers 视为不可重建。框角交叉验证：constellation 旋转（mod 90）与
    框角集体跳变矛盾 = 刚体不可能，判定检测伪影，返回 None。
    """
    keys = [key for key in observed if key in anchor]
    if len(keys) < min_inliers:
        return None
    total_matched = len(keys)
    pairs = [(anchor[key], observed[key]) for key in keys]

    # 旋转置信分级（ADR 0030-6）：≥4 槽可见时位置先验已可信——有框角证据时
    # 旋转走全相似解 + 框角交叉验证（框角是 mod 90 折叠量，|θ|>45° 的真旋转
    # 只有带标记槽位对能解出，位置相似解为主、框角互证伪影）；完全无框角证据
    # 时按「有块的板不动」只解平移（旋转 0，大旋转读数按观测伪影处理）；
    # ≤3 槽可见时才从位置对解旋转（手性约束下唯一物理解，issue #1889）
    fixed_rotation: float | None = None
    if len(pairs) >= 4 and not any(
        anchor_slot.frame_angle_deg is not None and observed_slot.frame_angle_deg is not None
        for anchor_slot, observed_slot in pairs
    ):
        fixed_rotation = 0.0

    def _fit(pairs: list[tuple[SlotObservation, SlotObservation]]) -> tuple[float, float, float]:
        if fixed_rotation is not None:
            return _fit_translation(pairs, fixed_rotation)
        return _fit_similarity(pairs)

    # 逐轮剔除最差残差重拟合（贪心稳健估计）：误识别离群槽（残留块 89mm 实锤）
    # 会污染整体最小二乘，单轮阈值剔除会被摊薄的残差漏掉；几何真矛盾时
    # 每轮剔除都无法收敛，最终 inlier 不足 → 诚实声明。
    while True:
        transform = _fit(pairs)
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
    # 基线护栏（两点定板，无论原生两槽还是剔除后剩两内点）：短基线旋转
    # 噪声不可控，宁可不估
    if (
        len(pairs) == 2
        and math.dist((pairs[0][0].x_m, pairs[0][0].y_m), (pairs[1][0].x_m, pairs[1][0].y_m)) < _MIN_PAIR_BASELINE_M
    ):
        return None

    rotation_deg = transform[2]
    # 框角交叉验证只在双侧都有建档角度的槽位对上进行；无角度对时跳过（位置几何已裁决）。
    # 旋转置信分级下 fixed_rotation 直接取自框角实测（或按板不动取 0），同源不再互证
    if fixed_rotation is not None:
        angle_deltas = []
    else:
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


__all__ = ["BoardTransform", "SlotObservation", "estimate_board_transform"]
