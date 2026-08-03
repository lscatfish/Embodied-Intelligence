from __future__ import annotations

from pathlib import Path

import pytest

from embodied_agent.motion.configuration import (
    ACTION_CATALOG,
    LegacyMotionProfiles,
    MotionActionId,
    MotionConfigurationRepository,
    OverrideConfirmation,
    OverrideConfirmationRequiredError,
    RevisionConflictError,
)


def test_motion_catalog_covers_all_business_flows() -> None:
    counts: dict[str, int] = {}
    for action in ACTION_CATALOG:
        counts[action.flow] = counts.get(action.flow, 0) + 1
        assert action.default_profile in {"VERY_SLOW", "SLOW", "MEDIUM"}
        assert action.recommended_max in {"SLOW", "MEDIUM", "FAST", "VERY_FAST"}

    assert counts == {
        "task1": 2,
        "task2": 13,
        "color_debug": 9,
        "homography": 2,
        "placement": 9,
        "manual": 5,
        "recovery": 5,
    }
    assert len({action.id for action in ACTION_CATALOG}) == 45


def test_legacy_profiles_migrate_by_action_semantics(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(
        tmp_path / "assignments.json",
        legacy=LegacyMotionProfiles(
            hover="FAST",
            descend="VERY_SLOW",
            ascend="SLOW",
            travel="VERY_FAST",
            calibration="VERY_SLOW",
        ),
    )

    snapshot = repository.load()

    assert snapshot.profile_for(MotionActionId.TASK2_PICK_APPROACH) == "FAST"
    assert snapshot.profile_for(MotionActionId.TASK2_PICK_DESCEND) == "VERY_SLOW"
    assert snapshot.profile_for(MotionActionId.TASK2_PICK_ASCEND) == "SLOW"
    assert snapshot.profile_for(MotionActionId.TASK2_SOURCE_OBSERVATION) == "VERY_FAST"
    assert snapshot.profile_for(MotionActionId.HOMOGRAPHY_SWEEP_MOVE) == "VERY_SLOW"
    # 放置校正微调旧语义为 calibration_gear，迁移必须跟随现场值而非固定档位
    assert snapshot.profile_for(MotionActionId.PLACEMENT_TRANSLATION_JOG) == "VERY_SLOW"
    assert snapshot.profile_for(MotionActionId.PLACEMENT_ROTATION_JOG) == "VERY_SLOW"
    # 手动点动旧语义固定 MEDIUM（move_rel/rotate_rel 默认参数），与现场档位无关
    assert snapshot.profile_for(MotionActionId.MANUAL_RELATIVE_TRANSLATION) == "MEDIUM"
    assert snapshot.profile_for(MotionActionId.MANUAL_RELATIVE_ROTATION) == "MEDIUM"


def test_save_requires_confirmation_for_new_override(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    current = repository.load()
    assignments = dict(current.assignments)
    action_id = MotionActionId.TASK2_PICK_DESCEND.value
    assignments[action_id] = "FAST"

    with pytest.raises(OverrideConfirmationRequiredError) as exc_info:
        repository.save(assignments, expected_revision=current.revision)

    assert exc_info.value.action_ids == (action_id,)

    saved = repository.save(
        assignments,
        expected_revision=current.revision,
        confirmations=(
            OverrideConfirmation(
                action_id=action_id,
                selected_profile="FAST",
                recommended_max="MEDIUM",
            ),
        ),
    )

    assert saved.revision == current.revision + 1
    assert saved.is_over_recommended(action_id) is True
    assert saved.is_override_confirmed(action_id) is True


def test_revision_conflict_preserves_latest_configuration(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    original = repository.load()
    first_draft = dict(original.assignments)
    first_draft[MotionActionId.MANUAL_NAMED_WAYPOINT.value] = "MEDIUM"
    repository.save(first_draft, expected_revision=original.revision)

    stale_draft = dict(original.assignments)
    stale_draft[MotionActionId.RECOVERY_MANUAL_HOME.value] = "MEDIUM"
    with pytest.raises(RevisionConflictError):
        repository.save(stale_draft, expected_revision=original.revision)

    latest = repository.load()
    assert latest.profile_for(MotionActionId.MANUAL_NAMED_WAYPOINT) == "MEDIUM"
    assert latest.profile_for(MotionActionId.RECOVERY_MANUAL_HOME) == "SLOW"


def test_loaded_snapshot_is_immutable(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    snapshot = repository.load()

    with pytest.raises(TypeError):
        snapshot.assignments[MotionActionId.TASK1_TASK_CARD_OBSERVATION.value] = "FAST"
