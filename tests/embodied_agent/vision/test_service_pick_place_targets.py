# SPDX-License-Identifier: Apache-2.0
"""VisionService 抓放目标组装（issue #637 → #1332 逐实例化 → #1397 收口）：L1 行为矩阵。

build_pick_target / build_place_in_slot_target / build_place_on_block_target /
build_recovery_target 是抓放高度组装唯一的 VisionService 公开入口（生产装配步 /
补偿学习 / 放置校正教学共用）。本文件按 L1 只断行为与闸：

- 公式数值（30/28mm 各顶面闭式）由 L0 锁定：`test_placement_height_math.py`
  （`free_top_z`/`slot_top_z`/`stack_top_z`，测试纪律「同一生产数学只锁一层」）。
  本文件只留两条指明豁免的集成数值锚（见下注释），不再整表重复闭式。
- 行为矩阵：质量闸未过、高度/支撑面缺失/NaN、instance_id 缺失、plane revision
  不一致全部结构化失败——不存在旧绝对 Z、全局块高、颜色默认高度兜底。
- 期望值独立手算（oracle），不复制生产公式。
"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from camera_model_testkit import build_backend, flange_pose, synthetic_model  # noqa: E402

from embodied_agent.vision.models import BlockMeasurement, HeightQuality, TrayObject  # noqa: E402
from embodied_agent.vision.opencv.backend import PlaneNotCalibratedError  # noqa: E402
from embodied_agent.vision.service import VisionService  # noqa: E402

_CAPTURE = flange_pose()
_TRAY_Z = 0.062  # 槽底接触高度（检测原样，平面存档口径）
_PRESS_M = 0.004  # 下压量（config grip_press_m 默认同量级）
_TABLE_TOUCH = 0.09  # 台面接触高度（build_backend 平面存档缺省）
_RELEASE_CLEARANCE = 0.010  # 恢复目标释放安全余量
_HEIGHT_30MM = 0.030
_HEIGHT_28MM = 0.028
_XY = (0.31, -0.12)
_SUPPORT_TOP_Z = 0.065  # 承载块顶面接触高度（当前重观测测量值）
# 高度档案 revision（#1399）：测量绑定/期望校验的测试常数
_HEIGHT_REV = 3


def _measurement(
    *,
    status: str = "valid",
    height_m: float | None = _HEIGHT_30MM,
    instance_id: str = "MV-test0001",
) -> BlockMeasurement:
    executable = status == "valid"
    return BlockMeasurement(
        instance_id=instance_id,
        color="红",
        size_mm=30.0,
        # 顶面接触 Z：台面基准缺失（height_m=None）时测量顶面仍完整（多目主真值）
        top_contact_z_m=None if not executable else (0.080 if height_m is None else 0.05 + height_m),
        top_world_z_m=None,
        height_m=height_m if executable else None,
        bound_frame_id="F-test0001" if executable else None,
        quality=HeightQuality(
            status=status,
            frame_count=2 if executable else 0,
            failure_count=0 if executable else 3,
            lateral_baseline_mm=70.0,
            parallax_deg=2.0,
        ),
        xy_m=_XY if executable else None,
        angle_deg=12.5 if executable else None,
        capture_pose=_CAPTURE if executable else None,
    )


def _make_tray() -> TrayObject:
    return TrayObject(x=0.42, y=0.21, z=_TRAY_Z, angle=-3.0, capture_pose=_CAPTURE, color="黄")


def _vision_without_planes(tmp_path) -> VisionService:
    """无平面存档的 VisionService（发布空平面后 reload backend）。"""
    store, backend, _ = build_backend(tmp_path)
    store.publish(synthetic_model(), plane_archives=None)
    backend.reload()
    return VisionService(vm=None, backend=backend)


@pytest.fixture
def vision(tmp_path) -> VisionService:
    """真实 store+OpenCV 后端的 VisionService（组装与后端解耦，仅提供真实服务面）。"""
    _store, backend, _archives = build_backend(tmp_path)
    return VisionService(vm=None, backend=backend)


class TestBuildPickTarget:
    def test_pick_target_end_to_end_numeric_anchor(self, vision):
        """豁免锚（评审 T-P2-1 留一条）：L1 组装端到端数值——真实 VisionService +
        真实平面存档 + 生产顶面函数组合，z = 台面 + 块高(30mm) − 下压量。

        公式闭式本身锁在 L0（test_placement_height_math.py）；本条只作集成
        接线锚（组装链全绿证据），不代表 L1 重复数学。
        """
        target = vision.build_pick_target(_measurement(height_m=_HEIGHT_30MM), press_m=_PRESS_M)
        assert target.z == pytest.approx(_TABLE_TOUCH + _HEIGHT_30MM - _PRESS_M, abs=1e-12)

    def test_pick_target_propagates_instance_geometry(self, vision):
        """XY/角度/拍照位姿透传多目测量；z 为有限数值（顶面解算结果）。"""
        target = vision.build_pick_target(_measurement(height_m=_HEIGHT_28MM), press_m=_PRESS_M)
        assert target.x == pytest.approx(_XY[0])
        assert target.y == pytest.approx(_XY[1])
        assert target.angle_deg == pytest.approx(12.5)
        assert target.capture_pose is _CAPTURE
        assert math.isfinite(target.z)

    @pytest.mark.parametrize("status", ["insufficient", "inconsistent", "unresolved"])
    def test_quality_gate_failure_raises(self, vision, status):
        """质量闸未过：结构化失败，不得进入抓取（无存档/历史高度兜底）。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_pick_target(_measurement(status=status), press_m=_PRESS_M)

    def test_height_missing_rejects_pick(self, vision):
        """块高缺失（台面基准缺失）：明确拒绝——不再按旧绝对 Z（测量顶面）直传兜底。"""
        with pytest.raises(ValueError, match="块高度"):
            vision.build_pick_target(_measurement(height_m=None), press_m=_PRESS_M)

    def test_instance_id_missing_rejects_pick(self, vision):
        """instance_id 缺失：明确拒绝（评论实现顺序第一步，S-P2-1）。"""
        with pytest.raises(ValueError, match="实例身份"):
            vision.build_pick_target(_measurement(instance_id=""), press_m=_PRESS_M)

    def test_pick_requires_table_plane(self, tmp_path):
        """台面平面未标定（存档为空）：抛 PlaneNotCalibratedError（现有无平面错误路径）。"""
        with pytest.raises(PlaneNotCalibratedError):
            _vision_without_planes(tmp_path).build_pick_target(_measurement(), press_m=_PRESS_M)


class TestBuildPlaceInSlotTarget:
    def test_slot_target_propagates_tray_geometry(self, vision):
        """XY 落槽位、角度取被放块（缺失回落 tray）、拍照位姿透传；z 有限。"""
        target = vision.build_place_in_slot_target(_make_tray(), _measurement(height_m=_HEIGHT_30MM))
        assert target.x == pytest.approx(0.42)
        assert target.y == pytest.approx(0.21)
        assert target.angle_deg == pytest.approx(12.5)
        assert target.capture_pose is _CAPTURE
        assert math.isfinite(target.z)

    def test_height_missing_rejects_slot_placement(self, vision):
        """块高未派生：入槽需要自身高度，显式拒绝。"""
        with pytest.raises(ValueError, match="块高度"):
            vision.build_place_in_slot_target(_make_tray(), _measurement(height_m=None))

    def test_instance_id_missing_rejects_slot_placement(self, vision):
        """被放块 instance_id 缺失：明确拒绝（S-P2-1）。"""
        with pytest.raises(ValueError, match="实例身份"):
            vision.build_place_in_slot_target(_make_tray(), _measurement(instance_id=""))


class TestBuildPlaceOnBlockTarget:
    def test_stack_target_propagates_support_xy(self, vision):
        """XY 落承载块顶面中心；z 有限（顶面解算结果）。"""
        support = replace(_measurement(height_m=_HEIGHT_28MM), top_contact_z_m=_SUPPORT_TOP_Z)
        target = vision.build_place_on_block_target(support, _measurement(height_m=_HEIGHT_30MM))
        assert target.x == pytest.approx(_XY[0])
        assert target.y == pytest.approx(_XY[1])
        assert math.isfinite(target.z)

    def test_support_gate_failure_rejects(self, vision):
        """承载块测量未过闸：叠放拒绝（承载面必须当前重新观测）。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_place_on_block_target(_measurement(status="inconsistent"), _measurement())

    def test_carried_height_missing_rejects(self, vision):
        with pytest.raises(ValueError, match="块高度"):
            support = replace(_measurement(), top_contact_z_m=_SUPPORT_TOP_Z)
            vision.build_place_on_block_target(support, _measurement(height_m=None))

    def test_instance_id_missing_rejects_stack(self, vision):
        """承载/被放任一 instance_id 缺失：明确拒绝（S-P2-1）。"""
        with pytest.raises(ValueError, match="实例身份"):
            vision.build_place_on_block_target(_measurement(instance_id=""), _measurement())
        with pytest.raises(ValueError, match="实例身份"):
            vision.build_place_on_block_target(_measurement(), _measurement(instance_id=""))


class TestPlaneRevisionValidation:
    """plane revision 闸（#1397）：不一致必须抛错，不静默用旧值；一致才组装。"""

    def test_plane_revision_returns_current_archive_revision(self, vision):
        assert vision.plane_revision() == 1  # build_backend 首次 publish

    def test_matching_revision_passes(self, vision):
        """四个 build_* 在 expected 与当前一致时正常组装（只断行为，不断闭式）。"""
        current = vision.plane_revision()
        target = vision.build_pick_target(_measurement(), press_m=_PRESS_M, expected_plane_revision=current)
        assert math.isfinite(target.z)
        slot = vision.build_place_in_slot_target(_make_tray(), _measurement(), expected_plane_revision=current)
        assert math.isfinite(slot.z)
        stack = vision.build_place_on_block_target(_measurement(), _measurement(), expected_plane_revision=current)
        assert math.isfinite(stack.z)
        recovery = vision.build_recovery_target(
            _measurement(),
            x_m=0.1,
            y_m=0.2,
            angle_deg=0.0,
            support_top_z_m=_SUPPORT_TOP_Z,
            table_touch_z_m=_TABLE_TOUCH,
            release_clearance_m=_RELEASE_CLEARANCE,
            expected_plane_revision=current,
        )
        assert math.isfinite(recovery.z)

    @pytest.mark.parametrize(
        "build",
        [
            lambda vision, expected: vision.build_pick_target(
                _measurement(), press_m=_PRESS_M, expected_plane_revision=expected
            ),
            lambda vision, expected: vision.build_place_in_slot_target(
                _make_tray(), _measurement(), expected_plane_revision=expected
            ),
            lambda vision, expected: vision.build_place_on_block_target(
                _measurement(), _measurement(), expected_plane_revision=expected
            ),
            lambda vision, expected: vision.build_recovery_target(
                _measurement(),
                x_m=0.1,
                y_m=0.2,
                angle_deg=0.0,
                support_top_z_m=None,
                table_touch_z_m=_TABLE_TOUCH,
                release_clearance_m=_RELEASE_CLEARANCE,
                expected_plane_revision=expected,
            ),
        ],
    )
    def test_revision_mismatch_raises(self, vision, build):
        """4 个 build_* 的 revision 不一致（期望 99 vs 当前 1）一律抛 ValueError。"""
        with pytest.raises(ValueError, match="revision 不一致"):
            build(vision, 99)

    def test_expected_revision_but_no_planes_raises(self, tmp_path):
        """调用方期望 revision 但存档无平面：按现有无平面错误路径抛 PlaneNotCalibratedError。"""
        with pytest.raises(PlaneNotCalibratedError):
            _vision_without_planes(tmp_path).build_pick_target(
                _measurement(), press_m=_PRESS_M, expected_plane_revision=1
            )


class TestHeightRevisionValidation:
    """height revision 闸（#1399 验收移交项，形态对齐 plane revision）：expected 与
    测量绑定高度档案 revision 不一致必须抛错（档案已重测/失效 = 旧高度作废），
    一致才组装；测量未绑定档案（None）且期望非 None = 明确拒绝。"""

    _HEIGHT_REV = 3

    def _carry(self, *, height_revision: int | None = _HEIGHT_REV) -> BlockMeasurement:
        return replace(_measurement(), height_revision=height_revision)

    def test_matching_height_revision_passes(self, vision):
        """4 个 build_* 在 expected 与测量绑定一致时正常组装（只断行为，不断闭式）。"""
        carry = self._carry()
        target = vision.build_pick_target(carry, press_m=_PRESS_M, expected_height_revision=self._HEIGHT_REV)
        assert math.isfinite(target.z)
        slot = vision.build_place_in_slot_target(_make_tray(), carry, expected_height_revision=self._HEIGHT_REV)
        assert math.isfinite(slot.z)
        stack = vision.build_place_on_block_target(_measurement(), carry, expected_height_revision=self._HEIGHT_REV)
        assert math.isfinite(stack.z)
        recovery = vision.build_recovery_target(
            carry,
            x_m=0.1,
            y_m=0.2,
            angle_deg=0.0,
            support_top_z_m=_SUPPORT_TOP_Z,
            table_touch_z_m=_TABLE_TOUCH,
            release_clearance_m=_RELEASE_CLEARANCE,
            expected_height_revision=self._HEIGHT_REV,
        )
        assert math.isfinite(recovery.z)

    @pytest.mark.parametrize(
        "build",
        [
            lambda vision, expected: vision.build_pick_target(
                replace(_measurement(), height_revision=_HEIGHT_REV),
                press_m=_PRESS_M,
                expected_height_revision=expected,
            ),
            lambda vision, expected: vision.build_place_in_slot_target(
                _make_tray(), replace(_measurement(), height_revision=_HEIGHT_REV), expected_height_revision=expected
            ),
            lambda vision, expected: vision.build_place_on_block_target(
                _measurement(), replace(_measurement(), height_revision=_HEIGHT_REV), expected_height_revision=expected
            ),
            lambda vision, expected: vision.build_recovery_target(
                replace(_measurement(), height_revision=_HEIGHT_REV),
                x_m=0.1,
                y_m=0.2,
                angle_deg=0.0,
                support_top_z_m=None,
                table_touch_z_m=_TABLE_TOUCH,
                release_clearance_m=_RELEASE_CLEARANCE,
                expected_height_revision=expected,
            ),
        ],
    )
    def test_height_revision_mismatch_raises(self, vision, build):
        """4 个 build_* 的 height revision 不一致（期望 99 vs 测量绑定 3）一律抛 ValueError。"""
        with pytest.raises(ValueError, match="revision 不一致"):
            build(vision, 99)

    def test_expected_revision_but_measurement_unbound_raises(self, vision):
        """测量未绑定高度档案（height_revision=None）且调用方期望 revision：明确
        拒绝（不得在未知高度上释放，不静默跳过校验）。"""
        with pytest.raises(ValueError, match="revision 不一致"):
            vision.build_recovery_target(
                self._carry(height_revision=None),
                x_m=0.1,
                y_m=0.2,
                angle_deg=0.0,
                support_top_z_m=None,
                table_touch_z_m=_TABLE_TOUCH,
                release_clearance_m=_RELEASE_CLEARANCE,
                expected_height_revision=self._HEIGHT_REV,
            )

    def test_expected_height_revision_default_none_skips_check(self, vision):
        """调用方不传 expected_height_revision（None）：不施加校验（旧调用语义）。"""
        target = vision.build_pick_target(self._carry(height_revision=None), press_m=_PRESS_M)
        assert math.isfinite(target.z)


class TestBuildRecoveryTarget:
    """恢复目标（#1397）：z = 释放平面 + 块高 + release_clearance。

    数值断言豁免（评审 T-P2-1）：恢复目标 = 顶面纯函数（L0 已锁）+ 释放余量
    与「承载面优先/台面回落」分支选择的组合，无纯函数载体，本层锁组合行为。
    """

    def test_recovery_on_support_top(self, vision):
        """释放平面 = 承载顶面：z = support_top + 块高 + clearance；XY/yaw 调用方传入。"""
        target = vision.build_recovery_target(
            _measurement(),
            x_m=0.10,
            y_m=0.20,
            angle_deg=5.0,
            support_top_z_m=_SUPPORT_TOP_Z,
            table_touch_z_m=_TABLE_TOUCH,
            release_clearance_m=_RELEASE_CLEARANCE,
        )
        assert target.z == pytest.approx(_SUPPORT_TOP_Z + _HEIGHT_30MM + _RELEASE_CLEARANCE, abs=1e-12)
        assert (target.x, target.y) == (0.10, 0.20)
        assert target.angle_deg == 5.0
        assert target.capture_pose is _CAPTURE

    def test_recovery_on_table_falls_back(self, vision):
        """承载平面缺失（None）→ 回落台面：z = table + 块高 + clearance。"""
        target = vision.build_recovery_target(
            _measurement(height_m=_HEIGHT_28MM),
            x_m=0.10,
            y_m=0.20,
            angle_deg=0.0,
            support_top_z_m=None,
            table_touch_z_m=_TABLE_TOUCH,
            release_clearance_m=_RELEASE_CLEARANCE,
        )
        assert target.z == pytest.approx(_TABLE_TOUCH + _HEIGHT_28MM + _RELEASE_CLEARANCE, abs=1e-12)

    def test_recovery_both_planes_invalid_raises(self, vision):
        """两释放平面都无效（承载 None + 台面 NaN）：明确抛错，不兜底。"""
        with pytest.raises(ValueError, match="不是有限数值"):
            vision.build_recovery_target(
                _measurement(),
                x_m=0.10,
                y_m=0.20,
                angle_deg=0.0,
                support_top_z_m=None,
                table_touch_z_m=math.nan,
                release_clearance_m=_RELEASE_CLEARANCE,
            )

    def test_recovery_quality_gate_failure_raises(self, vision):
        """携带块测量未过质量闸：不得构造恢复目标。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_recovery_target(
                _measurement(status="inconsistent"),
                x_m=0.10,
                y_m=0.20,
                angle_deg=0.0,
                support_top_z_m=_SUPPORT_TOP_Z,
                table_touch_z_m=_TABLE_TOUCH,
                release_clearance_m=_RELEASE_CLEARANCE,
            )

    def test_recovery_instance_id_missing_raises(self, vision):
        """携带块 instance_id 缺失：明确拒绝（S-P2-1）。"""
        with pytest.raises(ValueError, match="实例身份"):
            vision.build_recovery_target(
                _measurement(instance_id=""),
                x_m=0.10,
                y_m=0.20,
                angle_deg=0.0,
                support_top_z_m=_SUPPORT_TOP_Z,
                table_touch_z_m=_TABLE_TOUCH,
                release_clearance_m=_RELEASE_CLEARANCE,
            )
