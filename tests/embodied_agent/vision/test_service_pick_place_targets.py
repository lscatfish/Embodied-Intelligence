# SPDX-License-Identifier: Apache-2.0
"""VisionService 抓放目标组装（issue #637 → #1332 逐实例化 → #1397 收口）：行为矩阵。

build_pick_target / build_place_in_slot_target / build_place_on_block_target /
build_recovery_target 是抓放高度组装唯一的 VisionService 公开入口（生产装配步 /
补偿学习 / 放置校正教学共用）。本文件经公开接口锁新契约（#1397）：动作高度 =
当前支撑平面 + 块自身高度（公式单点在生产纯函数 free_top_z/slot_top_z/
stack_top_z，L0 数值另锁 test_placement_height_math.py，本文件只断行为与
revision 闸）；质量闸未过、高度/支撑面缺失或 NaN 直接结构化失败——不存在旧
绝对 Z、全局块高、颜色默认高度兜底。plane revision 不一致必须抛错（不静默
用旧值）。期望值由注入常数独立手算（oracle），不复制生产公式。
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


def _measurement(
    *,
    status: str = "valid",
    height_m: float | None = _HEIGHT_30MM,
) -> BlockMeasurement:
    executable = status == "valid"
    return BlockMeasurement(
        instance_id="MV-test0001",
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


@pytest.fixture
def vision(tmp_path) -> VisionService:
    """真实 store+OpenCV 后端的 VisionService（组装与后端解耦，仅提供真实服务面）。"""
    _store, backend, _archives = build_backend(tmp_path)
    return VisionService(vm=None, backend=backend)


class TestBuildPickTarget:
    def test_pick_target_from_table_plus_height_30mm(self, vision):
        """pick.z = 台面接触 + 块高(30mm) − 下压量（#1397 顶面由当前支撑面 + 块高解算）。"""
        target = vision.build_pick_target(_measurement(height_m=_HEIGHT_30MM), press_m=_PRESS_M)

        assert target.z == pytest.approx(_TABLE_TOUCH + _HEIGHT_30MM - _PRESS_M, abs=1e-12)
        assert target.x == pytest.approx(_XY[0])
        assert target.y == pytest.approx(_XY[1])
        assert target.angle_deg == pytest.approx(12.5)
        assert target.capture_pose is _CAPTURE

    def test_pick_target_28mm_block(self, vision):
        """28mm 块高：pick.z 随块高变化（验收 30/28mm 数值）。"""
        target = vision.build_pick_target(_measurement(height_m=_HEIGHT_28MM), press_m=_PRESS_M)
        assert target.z == pytest.approx(_TABLE_TOUCH + _HEIGHT_28MM - _PRESS_M, abs=1e-12)

    @pytest.mark.parametrize("status", ["insufficient", "inconsistent", "unresolved"])
    def test_quality_gate_failure_raises(self, vision, status):
        """质量闸未过：结构化失败，不得进入抓取（无存档/历史高度兜底）。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_pick_target(_measurement(status=status), press_m=_PRESS_M)

    def test_height_missing_rejects_pick(self, vision):
        """块高缺失（台面基准缺失）：明确拒绝——不再按旧绝对 Z（测量顶面）直传兜底。"""
        with pytest.raises(ValueError, match="块高度"):
            vision.build_pick_target(_measurement(height_m=None), press_m=_PRESS_M)

    def test_pick_requires_table_plane(self, tmp_path):
        """台面平面未标定（存档为空）：抛 PlaneNotCalibratedError（现有无平面错误路径）。"""
        store, backend, _ = build_backend(tmp_path)
        store.publish(synthetic_model(), plane_archives=None)
        backend.reload()
        sight = VisionService(vm=None, backend=backend)
        with pytest.raises(PlaneNotCalibratedError):
            sight.build_pick_target(_measurement(), press_m=_PRESS_M)


class TestBuildPlaceInSlotTarget:
    def test_slot_target_from_slot_floor_plus_height_30mm(self, vision):
        """入槽 z = 槽底接触(tray.z) + 被放实例自身高度（30mm）。"""
        target = vision.build_place_in_slot_target(_make_tray(), _measurement(height_m=_HEIGHT_30MM))

        assert target.z == pytest.approx(_TRAY_Z + _HEIGHT_30MM, abs=1e-12)
        assert target.x == pytest.approx(0.42)
        assert target.y == pytest.approx(0.21)
        assert target.capture_pose is _CAPTURE

    def test_slot_target_28mm_block(self, vision):
        """28mm 块高：入槽 z = 槽底 + 28mm（验收数值）。"""
        target = vision.build_place_in_slot_target(_make_tray(), _measurement(height_m=_HEIGHT_28MM))
        assert target.z == pytest.approx(_TRAY_Z + _HEIGHT_28MM, abs=1e-12)

    def test_height_missing_rejects_slot_placement(self, vision):
        """块高未派生：入槽需要自身高度，显式拒绝。"""
        with pytest.raises(ValueError, match="块高度"):
            vision.build_place_in_slot_target(_make_tray(), _measurement(height_m=None))


class TestBuildPlaceOnBlockTarget:
    def test_stacks_on_support_top_30mm(self, vision):
        """叠放 z = 承载实例顶面接触高度 + 被放实例自身高度（30mm）；XY 落承载块顶面中心。"""
        support = replace(_measurement(height_m=_HEIGHT_28MM), top_contact_z_m=_SUPPORT_TOP_Z)
        carried = _measurement()
        target = vision.build_place_on_block_target(support, carried)

        assert target.z == pytest.approx(_SUPPORT_TOP_Z + _HEIGHT_30MM, abs=1e-12)
        assert target.x == pytest.approx(_XY[0])
        assert target.y == pytest.approx(_XY[1])

    def test_stacks_28mm_carried(self, vision):
        """28mm 被放块：叠放 z = 承载顶面 + 28mm（验收数值）。"""
        support = replace(_measurement(), top_contact_z_m=_SUPPORT_TOP_Z)
        target = vision.build_place_on_block_target(support, _measurement(height_m=_HEIGHT_28MM))
        assert target.z == pytest.approx(_SUPPORT_TOP_Z + _HEIGHT_28MM, abs=1e-12)

    def test_support_gate_failure_rejects(self, vision):
        """承载块测量未过闸：叠放拒绝（承载面必须当前重新观测）。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_place_on_block_target(_measurement(status="inconsistent"), _measurement())

    def test_carried_height_missing_rejects(self, vision):
        with pytest.raises(ValueError, match="块高度"):
            support = replace(_measurement(), top_contact_z_m=_SUPPORT_TOP_Z)
            vision.build_place_on_block_target(support, _measurement(height_m=None))


class TestPlaneRevisionValidation:
    """plane revision 闸（#1397）：不一致必须抛错，不静默用旧值；一致才组装。"""

    def test_plane_revision_returns_current_archive_revision(self, vision):
        assert vision.plane_revision() == 1  # build_backend 首次 publish

    def test_matching_revision_passes(self, vision):
        current = vision.plane_revision()
        target = vision.build_pick_target(_measurement(), press_m=_PRESS_M, expected_plane_revision=current)
        assert target.z == pytest.approx(_TABLE_TOUCH + _HEIGHT_30MM - _PRESS_M, abs=1e-12)
        vision.build_place_in_slot_target(_make_tray(), _measurement(), expected_plane_revision=current)
        vision.build_place_on_block_target(_measurement(), _measurement(), expected_plane_revision=current)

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
        store, backend, _ = build_backend(tmp_path)
        store.publish(synthetic_model(), plane_archives=None)
        backend.reload()
        sight = VisionService(vm=None, backend=backend)
        with pytest.raises(PlaneNotCalibratedError):
            sight.build_pick_target(_measurement(), press_m=_PRESS_M, expected_plane_revision=1)


class TestBuildRecoveryTarget:
    """恢复目标（#1397）：z = 释放平面 + 块高 + release_clearance。"""

    def test_recovery_on_support_top(self, vision):
        """释放平面 = 承载顶面：z = support_top + 块高 + clearance。"""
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

    def test_recovery_on_table(self, vision):
        """释放平面 = 台面（无承载顶面）：z = table + 块高 + clearance。"""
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
