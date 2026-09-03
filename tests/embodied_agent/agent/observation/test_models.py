# SPDX-License-Identifier: Apache-2.0
"""探索状态域值对象查询（issue #1333）：binding_for 状态秩 / entities_for 类型过滤 /
relations_for 精确匹配 / 快照不可变。"""

from __future__ import annotations

import dataclasses

import pytest

from embodied_agent.agent.observation.models import (
    BlockOnSlotRelation,
    ExplorationFailure,
    ExplorationSnapshot,
    RegionStatus,
    RelationState,
    SemanticRegionBinding,
)
from embodied_agent.vision.models import BlockObservation, TraySlotObservation


def _binding(role: str, status: RegionStatus, *, reason: str = "") -> SemanticRegionBinding:
    return SemanticRegionBinding(
        role=role, status=status, site_ids=("obs_01",), evidence_ids=(), confidence=None, reason=reason
    )


def _slot(slot_id: str) -> TraySlotObservation:
    return TraySlotObservation(
        slot_id=slot_id,
        color=slot_id.removeprefix("T_"),
        center_xy_m=(0.30, 0.40),
        frame_angle_deg=5.0,
        source="direct_color",
        visible=True,
        line_quality=None,
        evidence_ids=(),
    )


def _block(instance_id: str, color: str) -> BlockObservation:
    return BlockObservation(
        instance_id=instance_id,
        color=color,
        size_mm=30.0,
        center_xy_m=(0.10, -0.20),
        top_contact_z_m=None,
        angle_deg=None,
        region_roles=("block_area",),
        evidence_ids=(),
    )


def _relation(instance_id: str, slot_id: str) -> BlockOnSlotRelation:
    return BlockOnSlotRelation(
        instance_id=instance_id,
        slot_id=slot_id,
        state=RelationState.CONFIRMED,
        established_by="placement_action",
        established_at="2026-09-03T00:00:00+00:00",
        evidence_ids=(),
    )


def _snapshot(**overrides) -> ExplorationSnapshot:
    fields = {
        "session_id": "s-1",
        "revision": 1,
        "regions": (_binding("tray_area", RegionStatus.CONFIRMED),),
        "observations": (),
        "entities": (_slot("T_RED"), _block("B_RED_1", "RED")),
        "relations": (_relation("B_RED_1", "T_RED"),),
        "failures": (ExplorationFailure(role="block_area", site_id="obs_02", reason="漏检"),),
    }
    return ExplorationSnapshot(**{**fields, **overrides})


class TestBindingFor:
    def test_returns_matching_role_binding(self):
        snapshot = _snapshot()
        assert snapshot.binding_for("tray_area") is snapshot.regions[0]

    def test_missing_role_returns_none(self):
        assert _snapshot().binding_for("block_area") is None

    def test_prefers_highest_status_rank(self):
        """confirmed > candidate > unresolved/inconsistent > unknown。"""
        low = _binding("tray_area", RegionStatus.UNKNOWN)
        high = _binding("tray_area", RegionStatus.CONFIRMED)
        mid = _binding("tray_area", RegionStatus.CANDIDATE)
        snapshot = _snapshot(regions=(low, high, mid))

        assert snapshot.binding_for("tray_area") is high

    def test_same_rank_takes_last_written(self):
        first = _binding("tray_area", RegionStatus.CONFIRMED, reason="first")
        second = _binding("tray_area", RegionStatus.CONFIRMED, reason="second")
        snapshot = _snapshot(regions=(first, second))

        assert snapshot.binding_for("tray_area") is second

    def test_unresolved_beats_unknown(self):
        unknown = _binding("block_area", RegionStatus.UNKNOWN)
        unresolved = _binding("block_area", RegionStatus.UNRESOLVED)
        snapshot = _snapshot(regions=(unknown, unresolved))

        assert snapshot.binding_for("block_area") is unresolved


class TestEntitiesFor:
    def test_tray_area_returns_all_slot_observations(self):
        slots = (_slot("T_RED"), _slot("T_GREEN"))
        snapshot = _snapshot(entities=(*slots, _block("B_RED_1", "RED")))

        assert snapshot.entities_for("tray_area") == slots

    def test_block_area_returns_all_block_observations(self):
        blocks = (_block("B_RED_1", "RED"), _block("B_CYAN_1", "CYAN"))
        snapshot = _snapshot(entities=(_slot("T_RED"), *blocks))

        assert snapshot.entities_for("block_area") == blocks

    def test_task_card_role_returns_empty(self):
        assert _snapshot().entities_for("task_card_1") == ()


class TestRelationsFor:
    def test_relations_for_slot_filters_by_slot(self):
        other = _relation("B_CYAN_1", "T_CYAN")
        snapshot = _snapshot(relations=(_relation("B_RED_1", "T_RED"), other))

        assert snapshot.relations_for("T_RED") == (
            BlockOnSlotRelation(
                instance_id="B_RED_1",
                slot_id="T_RED",
                state=RelationState.CONFIRMED,
                established_by="placement_action",
                established_at="2026-09-03T00:00:00+00:00",
                evidence_ids=(),
            ),
        )
        assert snapshot.relations_for("T_GREEN") == ()

    def test_relations_for_block_filters_by_instance(self):
        snapshot = _snapshot()

        assert snapshot.relations_for_block("B_RED_1")[0].slot_id == "T_RED"
        assert snapshot.relations_for_block("B_GHOST_9") == ()


class TestImmutability:
    def test_snapshot_is_frozen(self):
        with pytest.raises(dataclasses.FrozenInstanceError):
            _snapshot().revision = 2

    def test_binding_and_relation_are_frozen(self):
        with pytest.raises(dataclasses.FrozenInstanceError):
            _binding("tray_area", RegionStatus.CONFIRMED).role = "block_area"
        with pytest.raises(dataclasses.FrozenInstanceError):
            _relation("B_RED_1", "T_RED").state = RelationState.ANOMALOUS
