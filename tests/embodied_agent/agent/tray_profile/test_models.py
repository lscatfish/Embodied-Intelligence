# SPDX-License-Identifier: Apache-2.0
"""托盘构型档案数据契约与几何数学测试（issue #1376，L0 纯数学）。

断言只走公开接口；oracle 为性质断言（不变性/稳定性/边界），不复刻生产公式。
"""

from __future__ import annotations

import math

import pytest

from embodied_agent.agent.observation.models import TRAY_SLOT_COLORS
from embodied_agent.agent.tray_profile import (
    TRAY_PROFILE_SLOT_IDS,
    TraySlotLocal,
    compute_geometry_digest,
    localize_world_slots,
    pca_minor_axis_std,
)

from .tray_profile_testkit import digest_slots, grid_world_slots


def test_slot_ids_match_observation_tray_colors():
    """ "T_RED" 式槽键的色集合与观察域 TRAY_SLOT_COLORS 一致（集合唯一事实源锁定）。"""
    assert len(TRAY_PROFILE_SLOT_IDS) == 6
    assert {slot_id.removeprefix("T_") for slot_id in TRAY_PROFILE_SLOT_IDS} == TRAY_SLOT_COLORS


def test_slot_ids_order_locked():
    """槽键顺序逐项锁定（中文领域色序 = 红橙黄绿蓝紫），防未来加色时静默漂移。

    TRAY_PROFILE_SLOT_IDS 的顺序同时参与长轴方向消歧的槽键序兜底
    （_disambiguation_slot_id）：顺序漂移会静默改变局部系符号约定——顺序断言
    是防护网，加色时红并强制人工对齐（展示序唯一来源 = models._TRAY_COLORS，
    集合唯一事实源 = observation.models.TRAY_SLOT_COLORS）。
    """
    assert TRAY_PROFILE_SLOT_IDS == (
        "T_RED",
        "T_ORANGE",
        "T_YELLOW",
        "T_GREEN",
        "T_BLUE",
        "T_PURPLE",
    )


def test_digest_stable_within_noise():
    """坐标微扰 <2mm 不跨量化桶 → 指纹不变（5mm 量化稳定性）。"""
    base = digest_slots()
    perturbed = tuple(
        TraySlotLocal(slot.slot_id, slot.x_m + 0.001, slot.y_m - 0.002, slot.direction_deg) for slot in base
    )
    assert compute_geometry_digest(perturbed) == compute_geometry_digest(base)


def test_digest_changes_when_crossing_quantum():
    """>6mm 扰动跨量化桶 → 指纹变化。"""
    base = digest_slots()
    moved = tuple(TraySlotLocal(slot.slot_id, slot.x_m + 0.007, slot.y_m, slot.direction_deg) for slot in base)
    assert compute_geometry_digest(moved) != compute_geometry_digest(base)


def test_digest_ignores_direction():
    """方向角不参与指纹（槽几何与方向分离）。"""
    base = digest_slots()
    rotated_direction = tuple(TraySlotLocal(slot.slot_id, slot.x_m, slot.y_m, 40.0) for slot in base)
    assert compute_geometry_digest(rotated_direction) == compute_geometry_digest(base)


def test_localize_invariant_to_translation_and_rotation():
    """世界六槽整体平移+旋转后局部坐标与方向一致（容差 1e-6，旋转 30° 平移 (0.05, -0.03)）。"""
    base = grid_world_slots()
    localized = localize_world_slots(base)
    angle = 30.0
    cos_a, sin_a = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    tx, ty = 0.05, -0.03
    moved = [
        (
            slot_id,
            x_m * cos_a - y_m * sin_a + tx,
            x_m * sin_a + y_m * cos_a + ty,
            None if direction_deg is None else direction_deg + angle,
        )
        for slot_id, x_m, y_m, direction_deg in base
    ]
    re_localized = localize_world_slots(moved)
    for before, after in zip(localized, re_localized):
        assert before.slot_id == after.slot_id
        assert before.x_m == pytest.approx(after.x_m, abs=1e-6)
        assert before.y_m == pytest.approx(after.y_m, abs=1e-6)
        assert before.direction_deg == pytest.approx(after.direction_deg, abs=1e-6)


def test_localize_frame_conventions():
    """局部系约定：长轴为 x 正向、T_RED 局部 y ≥ 0、方向折叠到 [-45°, 45°)。"""
    localized = localize_world_slots(grid_world_slots())
    by_id = {slot.slot_id: slot for slot in localized}
    assert by_id["T_RED"].y_m >= 0.0
    xs = [slot.x_m for slot in localized]
    ys = [slot.y_m for slot in localized]
    assert max(xs) - min(xs) > max(ys) - min(ys)  # 2×3 网格：x 展布（3 列）> y 展布（2 行）
    for slot in localized:
        assert slot.direction_deg is not None
        assert -45.0 <= slot.direction_deg < 45.0


def test_pca_minor_axis_std_detects_collinear_input():
    """共线构型（全部槽在一条直线上）次轴标准差 ≈ 0 → 非共线判定输入成立。"""
    collinear = [
        ("T_RED", 0.0, 0.0, None),
        ("T_ORANGE", 0.085, 0.0, None),
        ("T_YELLOW", 0.17, 0.0, None),
        ("T_GREEN", 0.255, 0.0, None),
        ("T_BLUE", 0.34, 0.0, None),
        ("T_PURPLE", 0.425, 0.0, None),
    ]
    assert pca_minor_axis_std([(x_m, y_m) for _slot_id, x_m, y_m, _direction in collinear]) < 0.005


def test_pca_minor_axis_std_detects_valid_grid():
    """正常 2×3 网格（85mm 间距）次轴标准差 > 0.005（0.0425m，人口口径）。"""
    grid = grid_world_slots()
    assert pca_minor_axis_std([(x_m, y_m) for _slot_id, x_m, y_m, _direction in grid]) > 0.005
