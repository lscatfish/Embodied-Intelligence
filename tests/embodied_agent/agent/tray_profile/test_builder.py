# SPDX-License-Identifier: Apache-2.0
"""托盘构型档案受控建档测试（issue #1376，L1 服务对象 + tmp_path）。

非法六槽集合/共线构型显式失败（ValueError，不作静默兜底）；完整空托盘一帧
建档成功；二次建档 revision 递增且旧档案保留。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.tray_profile import (
    TRAY_PROFILE_SLOT_IDS,
    TrayProfileBuilder,
    TrayProfileStore,
    compute_geometry_digest,
)

from .tray_profile_testkit import grid_world_slots


def _builder(tmp_path) -> TrayProfileBuilder:
    return TrayProfileBuilder(TrayProfileStore(tmp_path / "tray_profile"))


def test_build_full_empty_tray_single_frame(tmp_path):
    """完整空托盘一帧六槽观测 → revision 1 档案（局部化 + 指纹 + 落盘）。"""
    store = TrayProfileStore(tmp_path / "tray_profile")
    builder = TrayProfileBuilder(store)
    profile = builder.build_from_observations(
        grid_world_slots(),
        model_id="TEST_TRAY",
        evidence_ids=["frame-1"],
    )
    assert profile.revision == 1
    assert profile.model_id == "TEST_TRAY"
    assert profile.evidence_ids == ("frame-1",)
    assert len(profile.slots) == 6
    assert {slot.slot_id for slot in profile.slots} == set(TRAY_PROFILE_SLOT_IDS)
    by_id = {slot.slot_id: slot for slot in profile.slots}
    assert by_id["T_RED"].y_m >= 0.0  # 长轴方向消歧：T_RED 局部 y ≥ 0
    assert all(-45.0 <= slot.direction_deg < 45.0 for slot in profile.slots)
    assert compute_geometry_digest(profile.slots) == profile.geometry_digest
    assert store.load() == profile
    assert (tmp_path / "tray_profile" / "rev-0001.json").is_file()


def test_build_rejects_missing_or_extra_slots(tmp_path):
    """缺槽/多槽都不是「空托盘完整六槽」→ 显式失败（不静默带伤建档）。"""
    builder = _builder(tmp_path)
    slots = grid_world_slots()
    with pytest.raises(ValueError, match="恰六"):
        builder.build_from_observations(slots[:5], model_id="M")
    with pytest.raises(ValueError, match="恰六"):
        builder.build_from_observations(slots + [("T_BLACK", 0.0, 0.0, None)], model_id="M")


def test_build_rejects_illegal_color_set(tmp_path):
    """非法色集合（缺六色槽键）显式失败。"""
    builder = _builder(tmp_path)
    slots = list(grid_world_slots())
    slots[0] = ("T_BLACK", slots[0][1], slots[0][2], slots[0][3])
    with pytest.raises(ValueError, match="slot_id 集合"):
        builder.build_from_observations(slots, model_id="M")


def test_build_rejects_duplicate_slot_id(tmp_path):
    """重复 slot_id 显式失败（六槽身份唯一）。"""
    builder = _builder(tmp_path)
    slots = list(grid_world_slots())
    slots[1] = (slots[0][0], slots[1][1], slots[1][2], slots[1][3])
    with pytest.raises(ValueError, match="slot_id 重复"):
        builder.build_from_observations(slots, model_id="M")


def test_build_rejects_non_finite_coordinate(tmp_path):
    """坐标非有限数（NaN）显式失败。"""
    builder = _builder(tmp_path)
    slots = list(grid_world_slots())
    slots[2] = (slots[2][0], float("nan"), slots[2][2], slots[2][3])
    with pytest.raises(ValueError, match="有限数"):
        builder.build_from_observations(slots, model_id="M")


def test_build_rejects_collinear(tmp_path):
    """共线/退化构型拒绝建档（次轴标准差 < 0.005m），且不落盘。"""
    store = TrayProfileStore(tmp_path / "tray_profile")
    builder = TrayProfileBuilder(store)
    collinear = [
        ("T_RED", 0.0, 0.0, None),
        ("T_ORANGE", 0.085, 0.0, None),
        ("T_YELLOW", 0.17, 0.0, None),
        ("T_GREEN", 0.255, 0.0, None),
        ("T_BLUE", 0.34, 0.0, None),
        ("T_PURPLE", 0.425, 0.0, None),
    ]
    with pytest.raises(ValueError, match="共线/退化"):
        builder.build_from_observations(collinear, model_id="M")
    assert store.latest_revision() == 0


def test_second_build_revision_increments_and_keeps_old(tmp_path):
    """二次建档：revision 递增、旧档案保留（档案不可变语义）。"""
    store = TrayProfileStore(tmp_path / "tray_profile")
    builder = TrayProfileBuilder(store)
    first = builder.build_from_observations(grid_world_slots(), model_id="MODEL-A", evidence_ids=["e-1"])
    second = builder.build_from_observations(grid_world_slots(), model_id="MODEL-B", evidence_ids=["e-2"])
    assert second.revision == 2
    assert first.revision == 1
    assert (tmp_path / "tray_profile" / "rev-0001.json").is_file()
    assert (tmp_path / "tray_profile" / "rev-0002.json").is_file()
    assert store.latest_revision() == 2
    assert store.load() == second
