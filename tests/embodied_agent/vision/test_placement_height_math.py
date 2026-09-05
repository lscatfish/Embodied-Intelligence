# SPDX-License-Identifier: Apache-2.0
"""动作高度顶面解算纯函数 L0 测试（issue #1397 数学收口）。

公式 = 支撑面接触 + 块自身高度（台面/槽底/承载顶面三种支撑，全米）。独立
oracle 为手算闭式值；缺失/NaN/±inf 一律抛错（不使用旧绝对 Z、全局块高、
颜色默认高度兜底）。assemble_* 组装纯函数消费本组顶面函数（消费关系
这里锁数值一层；服务行为矩阵另在 test_service_pick_place_targets.py）。
"""

from __future__ import annotations

import math

import pytest

from embodied_agent.robot.placement.math import (
    PickTarget,
    free_top_z,
    require_finite_height,
    slot_top_z,
    stack_top_z,
)
from embodied_agent.vision.models import BlockMeasurement, HeightQuality, TrayObject
from embodied_agent.vision.service import (
    assemble_pick_target,
    assemble_place_in_slot_target,
    assemble_place_on_block_target,
)
from robot_protocol.pose import RobotPose

_CAPTURE = RobotPose(x=0.4, y=0.0, z=0.3)

_TABLE = 0.09  # 台面接触高度
_SLOT_FLOOR = 0.062  # 槽底接触高度
_SUPPORT_TOP = 0.065  # 承载块顶面接触高度
_HEIGHT_30MM = 0.030
_HEIGHT_28MM = 0.028


def _measurement(height_m: float, *, contact_z: float | None = 0.05 + 0.030) -> BlockMeasurement:
    """最小可执行测量（目标公式只消费 height_m/top_contact_z_m/XY/angle/位姿/质量）。"""
    return BlockMeasurement(
        instance_id="MV-L0-0001",
        color="红",
        size_mm=30.0,
        top_contact_z_m=contact_z,
        top_world_z_m=None,
        height_m=height_m,
        bound_frame_id="F-L0-0001",
        quality=HeightQuality(status="valid"),
        xy_m=(0.31, -0.12),
        angle_deg=12.5,
        capture_pose=_CAPTURE,
    )


class TestTopZFunctions:
    """顶部面解算纯函数：30/28mm 与 NaN/None 闸。"""

    @pytest.mark.parametrize(
        "fn,args,expected",
        [
            (free_top_z, (_TABLE, _HEIGHT_30MM), _TABLE + _HEIGHT_30MM),
            (free_top_z, (_TABLE, _HEIGHT_28MM), _TABLE + _HEIGHT_28MM),
            (slot_top_z, (_SLOT_FLOOR, _HEIGHT_30MM), _SLOT_FLOOR + _HEIGHT_30MM),
            (slot_top_z, (_SLOT_FLOOR, _HEIGHT_28MM), _SLOT_FLOOR + _HEIGHT_28MM),
            (stack_top_z, (_SUPPORT_TOP, _HEIGHT_30MM), _SUPPORT_TOP + _HEIGHT_30MM),
            (stack_top_z, (_SUPPORT_TOP, _HEIGHT_28MM), _SUPPORT_TOP + _HEIGHT_28MM),
        ],
    )
    def test_plane_plus_height(self, fn, args, expected):
        """顶面 = 支撑面 + 块高（30mm/28mm 两个块高口径）。"""
        assert fn(*args) == pytest.approx(expected, abs=1e-12)

    @pytest.mark.parametrize(
        "fn",
        [free_top_z, slot_top_z, stack_top_z],
    )
    @pytest.mark.parametrize("bad", [None, math.nan, math.inf, -math.inf])
    def test_missing_or_non_finite_rejected(self, fn, bad):
        """任一端缺失/NaN/±inf：明确抛错，不静默用旧值。"""
        with pytest.raises(ValueError, match="缺失|不是有限数值"):
            fn(bad, _HEIGHT_30MM)
        with pytest.raises(ValueError, match="缺失|不是有限数值"):
            fn(_TABLE, bad)


class TestRequireFiniteHeight:
    """有限数值闸原语（顶面函数共用）。"""

    def test_passes_finite(self):
        assert require_finite_height(0.03, "块高度") == 0.03

    @pytest.mark.parametrize("bad", [None, math.nan, math.inf, -math.inf])
    def test_rejects(self, bad):
        with pytest.raises(ValueError):
            require_finite_height(bad, "块高度")


class TestAssembleConsumesTopZ:
    """assemble_* 组装 = 顶面函数 + 偏移量（pick 减下压），消费关系单点。"""

    def test_pick_target_table_plus_height_minus_press_30mm(self):
        target = assemble_pick_target(_measurement(_HEIGHT_30MM), press_m=0.004, table_touch_z_m=_TABLE)
        assert isinstance(target, PickTarget)
        assert target.z == pytest.approx(_TABLE + _HEIGHT_30MM - 0.004, abs=1e-12)

    def test_pick_target_28mm(self):
        target = assemble_pick_target(_measurement(_HEIGHT_28MM), press_m=0.004, table_touch_z_m=_TABLE)
        assert target.z == pytest.approx(_TABLE + _HEIGHT_28MM - 0.004, abs=1e-12)

    def test_place_in_slot_target_30mm(self):
        tray = TrayObject(x=0.42, y=0.21, z=_SLOT_FLOOR, angle=-3.0, capture_pose=_CAPTURE, color="黄")
        target = assemble_place_in_slot_target(tray, _measurement(_HEIGHT_30MM))
        assert target.z == pytest.approx(_SLOT_FLOOR + _HEIGHT_30MM, abs=1e-12)

    def test_place_on_block_target_28mm(self):
        support = _measurement(_HEIGHT_28MM, contact_z=_SUPPORT_TOP)
        target = assemble_place_on_block_target(support, _measurement(_HEIGHT_28MM))
        assert target.z == pytest.approx(_SUPPORT_TOP + _HEIGHT_28MM, abs=1e-12)
