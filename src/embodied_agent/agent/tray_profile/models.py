# SPDX-License-Identifier: Apache-2.0
"""静态托盘六槽构型档案数据契约（#1339 W1 / issue #1376）。

托盘模型拆两层：本模块的静态 ``TrayConstellationProfile``（托盘型号固定的六槽
颜色身份、局部坐标、方向与构型指纹）与每局动态基线（归后续批次）。本模块只做
静态档案的数据契约与几何数学（局部化 / 构型指纹 / 共线判定口径），不持有任何
运行时状态、不做 I/O。

坐标系与角度约定（docs/design/coordinate-system.md）：局部系原点 = 六槽质心，
构型坐标系 x 正向 = 构型长轴（2D PCA 主方向），y = 长轴逆时针 90°；角度逆时针
为正，方向角经 ``robot_protocol.placement_math.wrap_yaw_deviation_deg`` 折叠到
[-45°, 45°)（方形槽 90° 对称下的唯一可观测窗口）。
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from robot_protocol.colors import BLOCK_ONLY_COLORS, ZH_TO_EN
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.workspace_keys import constellation_key

# 托盘六槽英文色（红橙黄绿蓝紫）有序展示序：派生自 robot_protocol.colors.ZH_TO_EN
# 规范序（红橙黄绿蓝紫青粉棕）减去块专色 BLOCK_ONLY_COLORS（青粉棕）——与六槽
# 集合唯一事实源 observation.models.TRAY_SLOT_COLORS 同源（同一机器人色表），
# 色表增色时本元组自动跟随；元组只锁定展示顺序（test_models 顺序断言防规范序漂移）。
_TRAY_COLORS: tuple[str, ...] = tuple(c for c in ZH_TO_EN.values() if c not in BLOCK_ONLY_COLORS)

# 六色槽缝键（"T_RED" 式）
TRAY_PROFILE_SLOT_IDS: tuple[str, ...] = tuple(constellation_key("tray", color) for color in _TRAY_COLORS)

# 构型几何量化步长（5mm）：指纹以量化后几何为输入，mm 级检测噪声不改变指纹
GEOMETRY_QUANT_M = 0.005


@dataclass(frozen=True)
class TraySlotLocal:
    """单槽局部坐标（构型坐标系）。

    - ``slot_id``："T_RED" 式英文缝键（六色槽键）；
    - ``x_m`` / ``y_m``：槽心在构型局部系中的坐标（米）；
    - ``direction_deg``：槽局部方向（mod 90 规范角，即 wrap 后 [-45°, 45°)），
      未建档为 ``None``。
    """

    slot_id: str
    x_m: float
    y_m: float
    direction_deg: float | None


@dataclass(frozen=True)
class TrayConstellationProfile:
    """一次静态托盘构型档案（不可变快照）。

    静态属性：托盘型号固定后，六槽颜色身份与相对几何不再变化（区别于每局动态
    基线）。``revision`` ≥ 1 单调递增；``slots`` 恰六槽；``geometry_digest``
    是对槽几何的完整性自校验指纹（见 compute_geometry_digest）。
    """

    profile_id: str
    revision: int
    model_id: str
    slots: tuple[TraySlotLocal, ...]
    created_at: str  # UTC ISO-8601
    evidence_ids: tuple[str, ...]
    geometry_digest: str


def _quantized_m(value: float) -> float:
    """5mm 量化（round 到最近量化格）；-0.0 归一为 0.0 保证指纹文本稳定。"""
    quantized = round(value / GEOMETRY_QUANT_M) * GEOMETRY_QUANT_M
    return 0.0 if quantized == 0.0 else quantized


def compute_geometry_digest(slots: Sequence[TraySlotLocal]) -> str:
    """构型几何指纹：各坐标分量 5mm 量化后按 slot_id 排序序列化，SHA-256 前 12 位。

    ``槽未排序输入也得到同一指纹``——先按 slot_id 排序再序列化（slot_id 集合
    固定为六色槽键，排序确定）。方向角不参与指纹（方向与几何分离）。

    用途 = 档案完整性自校验（store.load 时重算比对，防手改档案）；**不做**跨次
    建档相等断言——检测噪声 mm 级，精确相等无意义。
    """
    ordered = sorted(slots, key=lambda slot: slot.slot_id)
    parts = [f"{slot.slot_id}:{_quantized_m(slot.x_m):.3f},{_quantized_m(slot.y_m):.3f}" for slot in ordered]
    return hashlib.sha256(";".join(parts).encode("utf-8")).hexdigest()[:12]


def _eig_axes_xy(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """2D 点集协方差（population 口径 ddof=0）特征分解，特征值升序（eigh）。

    localize_world_slots 与 pca_minor_axis_std 共用同一协方差口径：特征值即主/
    次轴方差，平方根即对应轴标准差（人口口径）。
    """
    centered = points - points.mean(axis=0)
    return np.linalg.eigh(centered.T @ centered / len(centered))


def pca_minor_axis_std(points_xy: Sequence[tuple[float, float]]) -> float:
    """构型次轴标准差（米，population 口径）：PCA 非共线校验的共享实现。

    即协方差最小特征值平方根。共线/退化构型 ≈ 0；正常六槽构型（如 85mm 间距
    2×3 网格）远大于 0.005m。build_from_observations 以 0.005m 为下限拒绝
    共线/退化构型。
    """
    points = np.asarray(points_xy, dtype=float)
    if points.size == 0:
        raise ValueError("点集为空，无法计算构型次轴标准差")
    eigen_values, _ = _eig_axes_xy(points)
    return math.sqrt(max(float(eigen_values[0]), 0.0))


def _world_points(world_slots: Sequence[tuple[str, float, float, float | None]]) -> np.ndarray:
    return np.asarray([(slot[1], slot[2]) for slot in world_slots], dtype=float)


def _disambiguation_slot_id(local_y_by_id: dict[str, float]) -> str | None:
    """长轴方向消歧槽：优先 T_RED（|y| ≥ 1e-9），否则槽键序首个 y 非零槽。

    返回 None 表示全部槽 |y| < 1e-9（完全共线于长轴）——此时方向不影响局部
    坐标，保持特征分解既定方向即可。
    """
    for slot_id in TRAY_PROFILE_SLOT_IDS:
        y = local_y_by_id.get(slot_id)
        if y is not None and abs(y) >= 1e-9:
            return slot_id
    return None


def localize_world_slots(
    world_slots: Sequence[tuple[str, float, float, float | None]],
) -> tuple[TraySlotLocal, ...]:
    """世界系六槽 → 局部构型系（质心平移 + PCA 长轴为 x 正向；纯函数，不做 I/O）。

    输入 (slot_id, x_m, y_m, direction_deg|None) 世界系六槽。局部系：原点 = 六槽
    质心；x 正向 = 构型长轴（2D 协方差主特征向量，population 口径）；y = 长轴
    逆时针 90°。长轴方向符号以「T_RED 槽局部 y ≥ 0」消歧，T_RED 的 |y| < 1e-9
    时改用槽键序首个 y 非零槽消歧；direction_deg 随旋转角变换后经
    ``wrap_yaw_deviation_deg`` 折叠到 [-45°, 45°)（None 保持 None）。

    结果对整板平移/旋转不变（容差浮点级）。调用方（builder）负责恰六槽集合与
    共线校验，本函数对任意非空点集给出确定结果。
    """
    if not world_slots:
        raise ValueError("world_slots 为空，无法局部化六槽构型")
    points = _world_points(world_slots)
    centroid = points.mean(axis=0)
    centered = points - centroid
    _eigen_values, eigen_vectors = _eig_axes_xy(points)
    long_axis = eigen_vectors[:, 1]  # 最大特征值对应特征向量（eigh 升序）
    ortho_axis = np.array([-long_axis[1], long_axis[0]])  # 长轴逆时针 90°
    local_y = centered @ ortho_axis
    local_y_by_id = dict(zip([slot[0] for slot in world_slots], local_y))
    disambiguation = _disambiguation_slot_id(local_y_by_id)
    if disambiguation is not None and float(local_y_by_id[disambiguation]) < 0.0:
        long_axis = -long_axis
        ortho_axis = -ortho_axis
        local_y = -local_y
    local_x = centered @ long_axis
    theta_deg = math.degrees(math.atan2(float(long_axis[1]), float(long_axis[0])))
    result = []
    for (slot_id, _x_m, _y_m, direction_deg), x_local, y_local in zip(world_slots, local_x, local_y):
        local_direction = wrap_yaw_deviation_deg(direction_deg - theta_deg) if direction_deg is not None else None
        result.append(
            TraySlotLocal(slot_id=slot_id, x_m=float(x_local), y_m=float(y_local), direction_deg=local_direction)
        )
    return tuple(result)


__all__ = [
    "GEOMETRY_QUANT_M",
    "TRAY_PROFILE_SLOT_IDS",
    "TrayConstellationProfile",
    "TraySlotLocal",
    "compute_geometry_digest",
    "localize_world_slots",
    "pca_minor_axis_std",
]
