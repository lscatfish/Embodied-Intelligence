# SPDX-License-Identifier: Apache-2.0
"""VisionService 抓放目标组装（issue #637 → #1332 逐实例化）：高度语义单点的行为矩阵。

build_pick_target / build_place_in_slot_target / build_place_on_block_target 是
全仓抓放高度组装唯一实现（生产装配步 / 补偿学习 / 放置校正教学共用）。
本文件经 VisionService 公开接口锁新契约：高度一律来自多目 BlockMeasurement
（顶面接触 Z 主真值 + 台面基准派生块高），质量闸未过或高度缺失直接结构化
失败——不存在存档兜底或原 z 不动分支（issue #1332 决议 19）。期望值由
注入的测量常数独立手算（oracle），不复制生产公式。
"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import build_backend, flange_pose  # noqa: E402

from embodied_agent.vision.models import BlockMeasurement, HeightQuality, TrayObject  # noqa: E402
from embodied_agent.vision.service import VisionService  # noqa: E402

_CAPTURE = flange_pose()
_TRAY_Z = 0.062  # 槽面接触高度（检测原样）
_PRESS_M = 0.004  # 下压量（config grip_press_m 默认同量级）
_TOP_CONTACT_Z = 0.055  # 多目三角化顶面接触高度
_TABLE_TOUCH = 0.02  # 台面接触基准（平面存档）
_HEIGHT = _TOP_CONTACT_Z - _TABLE_TOUCH  # 派生块高（独立手算 oracle）
_XY = (0.31, -0.12)


def _measurement(
    *,
    status: str = "valid",
    contact_z: float | None = _TOP_CONTACT_Z,
    height_m: float | None = _HEIGHT,
) -> BlockMeasurement:
    executable = status == "valid"
    return BlockMeasurement(
        instance_id="MV-test0001",
        color="红",
        size_mm=30.0,
        top_contact_z_m=contact_z if executable else None,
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
    def test_assembles_from_instance_measurement(self, vision):
        """pick.z = 当前实例顶面接触 Z − 下压量；XY/角度/绑定帧透传多目结果。"""
        target = vision.build_pick_target(_measurement(), press_m=_PRESS_M)

        assert target.z == pytest.approx(_TOP_CONTACT_Z - _PRESS_M, abs=1e-12)
        assert target.x == pytest.approx(_XY[0])
        assert target.y == pytest.approx(_XY[1])
        assert target.angle_deg == pytest.approx(12.5)
        assert target.capture_pose is _CAPTURE

    @pytest.mark.parametrize("status", ["insufficient", "inconsistent", "unresolved"])
    def test_quality_gate_failure_raises(self, vision, status):
        """质量闸未过：结构化失败，不得进入抓取（无存档/历史高度兜底）。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_pick_target(_measurement(status=status), press_m=_PRESS_M)

    def test_table_baseline_missing_still_picks_by_top_z(self, vision):
        """台面基准缺失（height_m=None）：顶面接触 Z 仍在，抓取照常执行。"""
        target = vision.build_pick_target(_measurement(height_m=None), press_m=_PRESS_M)
        assert target.z == pytest.approx(_TOP_CONTACT_Z - _PRESS_M, abs=1e-12)


class TestBuildPlaceInSlotTarget:
    def test_lifts_by_carried_height(self, vision):
        """入槽 z = 槽面接触(tray.z) + 被放实例自身高度；XY 落槽位。"""
        target = vision.build_place_in_slot_target(_make_tray(), _measurement())

        assert target.z == pytest.approx(_TRAY_Z + _HEIGHT, abs=1e-12)
        assert target.x == pytest.approx(0.42)
        assert target.y == pytest.approx(0.21)
        assert target.capture_pose is _CAPTURE

    def test_height_missing_rejects_slot_placement(self, vision):
        """块高未派生（台面基准缺失）：入槽需要自身高度，显式拒绝。"""
        with pytest.raises(ValueError, match="块高未确定"):
            vision.build_place_in_slot_target(_make_tray(), _measurement(height_m=None))


class TestBuildPlaceOnBlockTarget:
    def test_stacks_on_support_top(self, vision):
        """叠放 z = 承载实例顶面接触 Z + 被放实例自身高度；XY 落承载块顶面中心。"""
        support = _measurement(contact_z=_TOP_CONTACT_Z + 0.01)
        carried = _measurement()
        target = vision.build_place_on_block_target(support, carried)

        assert target.z == pytest.approx(_TOP_CONTACT_Z + 0.01 + _HEIGHT, abs=1e-12)
        assert target.x == pytest.approx(_XY[0])
        assert target.y == pytest.approx(_XY[1])

    def test_support_gate_failure_rejects(self, vision):
        """承载块测量未过闸：叠放拒绝（承载面必须当前重新观测）。"""
        with pytest.raises(ValueError, match="质量闸"):
            vision.build_place_on_block_target(_measurement(status="inconsistent"), _measurement())

    def test_carried_height_missing_rejects(self, vision):
        with pytest.raises(ValueError, match="块高未确定"):
            vision.build_place_on_block_target(_measurement(), _measurement(height_m=None))
