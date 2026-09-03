# SPDX-License-Identifier: Apache-2.0
"""探索状态域值对象查询（issue #1333）：binding_for 状态秩 / entities_for 类型过滤 /
relations_for 精确匹配 / 快照不可变。"""

from __future__ import annotations

import dataclasses

import pytest

from embodied_agent.agent.observation.models import (
    BlockCandidateObservation,
    BlockObservation,
    BlockOnSlotRelation,
    BlockTrack,
    ExplorationFailure,
    ExplorationSnapshot,
    ObservationAmbiguity,
    ObservationTransition,
    RegionStatus,
    RelationState,
    SceneClassification,
    SemanticRegionBinding,
    TrackState,
)
from embodied_agent.calibration.board.pose import BoardTransform
from embodied_agent.vision.models import TraySlotObservation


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


# ─── 物块实体身份值对象（issue #1331 W1 迁入本模块） ───


def _candidate(candidate_id: str = "sess:1:0") -> BlockCandidateObservation:
    return BlockCandidateObservation(
        candidate_id=candidate_id,
        color="RED",
        size_mm=30.0,
        center_xy_m=(0.10, -0.20),
        position_sigma_m=0.005,
        angle_deg=5.0,
        detection_quality=0.95,
        region_roles=("block_area",),
        evidence_ids=("ev-1",),
    )


def _track(instance_id: str = "B_RED_1", *, state: TrackState = TrackState.ACTIVE) -> BlockTrack:
    return BlockTrack(
        instance_id=instance_id,
        color="RED",
        size_mm=30.0,
        state=state,
        last_center_xy_m=(0.10, -0.20),
        position_sigma_m=0.005,
        last_angle_deg=5.0,
        last_seen_revision=3,
        relation_slot_id=None,
        evidence_ids=("ev-1",),
    )


class TestTrackState:
    def test_values(self):
        assert TrackState.ACTIVE.value == "active"
        assert TrackState.OCCLUDED.value == "occluded"
        assert TrackState.ENDED.value == "ended"

    def test_is_str_enum(self):
        assert str(TrackState.ACTIVE) == "active"


class TestBlockObservation:
    def test_constructible_and_immutable(self):
        block = _block("B_RED_1", "RED")
        assert block.instance_id == "B_RED_1"
        assert block.color == "RED"
        assert block.size_mm == 30.0
        with pytest.raises(dataclasses.FrozenInstanceError):
            block.size_mm = 28.0

    def test_new_fields_default_to_empty_and_none(self):
        """candidate_id/position_sigma_m 是新增字段：缺省空串与 None（未回链/未知）。"""
        block = _block("B_RED_1", "RED")
        assert block.candidate_id == ""
        assert block.position_sigma_m is None

    def test_new_fields_assignable_at_construction(self):
        block = BlockObservation(
            instance_id="B_RED_1",
            candidate_id="sess:1:0",
            color="RED",
            size_mm=30.0,
            center_xy_m=(0.10, -0.20),
            position_sigma_m=0.005,
            top_contact_z_m=None,
            angle_deg=5.0,
            region_roles=("block_area",),
            evidence_ids=("ev-1",),
        )
        assert block.candidate_id == "sess:1:0"
        assert block.position_sigma_m == 0.005


class TestBlockCandidateObservation:
    def test_constructible_and_immutable(self):
        candidate = _candidate()
        assert candidate.candidate_id == "sess:1:0"
        assert candidate.color == "RED"
        with pytest.raises(dataclasses.FrozenInstanceError):
            candidate.center_xy_m = (0.0, 0.0)


class TestBlockTrack:
    def test_constructible_and_immutable(self):
        track = _track()
        assert track.instance_id == "B_RED_1"
        assert track.state is TrackState.ACTIVE
        assert track.last_seen_revision == 3
        with pytest.raises(dataclasses.FrozenInstanceError):
            track.state = TrackState.ENDED


class TestObservationAmbiguity:
    def test_constructible_and_immutable(self):
        ambiguity = ObservationAmbiguity(
            candidate_ids=("sess:1:0",),
            possible_instance_ids=("B_RED_1", "B_RED_2"),
            possible_slot_ids=(),
            reason="无法唯一关联",
            evidence_ids=("ev-1",),
        )
        assert ambiguity.candidate_ids == ("sess:1:0",)
        assert ambiguity.possible_instance_ids == ("B_RED_1", "B_RED_2")
        assert ambiguity.possible_slot_ids == ()
        with pytest.raises(dataclasses.FrozenInstanceError):
            ambiguity.reason = "已改"


class TestObservationTransition:
    KINDS = (
        "new",
        "stable",
        "moved",
        "occluded",
        "reappeared",
        "ambiguous",
        "board_moved",
        "board_inconsistent",
        "capture_failed",
    )
    SCOPES = ("block", "tray", "scene", "capture")

    def _transition(self, kind: str, scope: str) -> ObservationTransition:
        return ObservationTransition(
            kind=kind,
            scope=scope,
            instance_id="B_RED_1" if scope == "block" else None,
            previous_xy_m=(0.10, -0.20),
            current_xy_m=(0.11, -0.19),
            board_transform=None,
            evidence_ids=("ev-1",),
            reason="测试",
        )

    def test_all_kinds_and_scopes_construct(self):
        for kind in self.KINDS:
            for scope in self.SCOPES:
                transition = self._transition(kind, scope)
                assert transition.kind == kind
                assert transition.scope == scope

    def test_board_transform_field_carries_transform(self):
        """板事件经 board_transform 字段携带整板刚体变换结构。"""
        transform = BoardTransform(dx_m=0.05, dy_m=0.0, rotation_deg=2.0, inlier_count=6, rms_residual_m=0.001)
        transition = ObservationTransition(
            kind="board_moved",
            scope="tray",
            instance_id=None,
            previous_xy_m=None,
            current_xy_m=None,
            board_transform=transform,
            evidence_ids=("ev-1",),
            reason="板整体平移",
        )
        assert transition.board_transform == transform
        assert transition.board_transform.dx_m == 0.05

    def test_multi_event_coexistence(self):
        """一个快照允许多个事件共存（issue #1331 §六）。"""
        events = tuple(self._transition(kind, "block") for kind in self.KINDS)
        snapshot = _snapshot(transitions=events)
        assert len(snapshot.transitions) == len(self.KINDS)
        assert {transition.kind for transition in snapshot.transitions} == set(self.KINDS)

    def test_immutable(self):
        with pytest.raises(dataclasses.FrozenInstanceError):
            self._transition("stable", "block").reason = "已改"


class TestExplorationSnapshotEntityQueries:
    def test_tracks_and_transitions_default_empty(self):
        snapshot = _snapshot()
        assert snapshot.tracks == ()
        assert snapshot.transitions == ()

    def test_block_for_returns_matching_observation(self):
        snapshot = _snapshot()
        assert snapshot.block_for("B_RED_1") is not None
        assert snapshot.block_for("B_RED_1").instance_id == "B_RED_1"
        assert snapshot.block_for("B_GHOST_9") is None

    def test_active_blocks_filters_by_color(self):
        snapshot = _snapshot()
        blocks = snapshot.active_blocks()
        assert len(blocks) == 1
        assert snapshot.active_blocks(color="RED")[0].instance_id == "B_RED_1"
        assert snapshot.active_blocks(color="CYAN") == ()

    def test_track_for_returns_matching_track(self):
        snapshot = _snapshot(tracks=(_track("B_RED_1"), _track("B_CYAN_1")))
        assert snapshot.track_for("B_CYAN_1").instance_id == "B_CYAN_1"
        assert snapshot.track_for("B_GHOST_9") is None

    def test_scene_classification_ambiguities_and_transitions_default_empty(self):
        classification = SceneClassification(
            slots=(),
            blocks=(),
            status="ok",
            reason="",
        )
        assert classification.ambiguities == ()
        assert classification.transitions == ()
