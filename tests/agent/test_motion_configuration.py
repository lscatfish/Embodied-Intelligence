from __future__ import annotations

import json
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
        "homography": 2,
        "placement": 9,
        "manual": 5,
        "recovery": 5,
    }
    assert len({action.id for action in ACTION_CATALOG}) == 36


def test_load_migrates_document_after_action_catalog_change(tmp_path: Path) -> None:
    """动作目录收缩后，旧现场文件（含 color_debug.* 键）加载时自动迁移并落盘。

    迁移保留目录内键的现场值，丢弃目录外旧键，补齐目录内缺失键的默认值，
    并推进 revision；迁移后仍严格校验（键集合必须与目录完全一致）。
    """
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    current = repository.load()
    path = tmp_path / "assignments.json"
    legacy = {
        "schema_version": 1,
        "revision": current.revision,
        "assignments": {
            **dict(current.assignments),
            "color_debug.target_observation": "FAST",
        },
        "confirmations": [],
    }
    del legacy["assignments"][MotionActionId.TASK1_RETURN_HOME.value]
    legacy["assignments"][MotionActionId.TASK2_PICK_APPROACH.value] = "VERY_SLOW"
    path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    migrated = repository.load()

    assert migrated.revision == current.revision + 1
    assert set(migrated.assignments) == {action.id for action in ACTION_CATALOG}
    assert "color_debug.target_observation" not in migrated.assignments
    assert migrated.profile_for(MotionActionId.TASK1_RETURN_HOME) == "MEDIUM"
    assert migrated.profile_for(MotionActionId.TASK2_PICK_APPROACH) == "VERY_SLOW"

    persisted = MotionConfigurationRepository(path).load()
    assert persisted.revision == migrated.revision
    assert set(persisted.assignments) == set(migrated.assignments)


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
        snapshot.assignments[MotionActionId.TASK1_SCENE_OBSERVATION.value] = "FAST"
