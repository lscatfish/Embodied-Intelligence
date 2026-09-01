# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodied_agent.motion.configuration import (
    ACTION_CATALOG,
    MotionActionId,
    MotionConfigurationError,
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


class TestLoadRejectsInvalidDocument:
    """#581 显式报错口径回归：load() 对非法文档一律抛 MotionConfigurationError 且不改写文件。

    动作目录键迁移删除后，键集与目录不一致/非法档位/schema_version 不匹配不再静默自愈，
    由 _read_document/_validate_assignments 显式报错（该抛就抛），此处锁定新错误语义。
    """

    @staticmethod
    def _base_document(repository: MotionConfigurationRepository) -> dict:
        return {
            "schema_version": 1,
            "revision": repository.load().revision,
            "assignments": dict(repository.load().assignments),
            "confirmations": [],
        }

    def test_load_rejects_document_with_missing_action_keys(self, tmp_path: Path) -> None:
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        document = self._base_document(repository)
        del document["assignments"][MotionActionId.TASK1_RETURN_HOME.value]
        path = tmp_path / "assignments.json"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(MotionConfigurationError, match="missing"):
            repository.load()

    def test_load_rejects_document_with_unknown_action_keys(self, tmp_path: Path) -> None:
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        document = self._base_document(repository)
        document["assignments"]["color_debug.target_observation"] = "FAST"
        path = tmp_path / "assignments.json"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(MotionConfigurationError, match="unknown"):
            repository.load()

    def test_load_rejects_invalid_gear_without_writing(self, tmp_path: Path) -> None:
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        current = repository.load()
        document = self._base_document(repository)
        document["assignments"][MotionActionId.TASK1_SCENE_OBSERVATION.value] = "INVALID_GEAR"
        path = tmp_path / "assignments.json"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(MotionConfigurationError, match="未知速度挡位"):
            repository.load()

        persisted = json.loads(path.read_text(encoding="utf-8"))
        assert persisted["revision"] == current.revision
        assert persisted["assignments"][MotionActionId.TASK1_SCENE_OBSERVATION.value] == "INVALID_GEAR"

    def test_load_rejects_unsupported_schema_version(self, tmp_path: Path) -> None:
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        path = tmp_path / "assignments.json"
        path.write_text('{"schema_version": 99}', encoding="utf-8")

        with pytest.raises(MotionConfigurationError, match="schema_version"):
            repository.load()

    @pytest.mark.parametrize("payload", ["[]", "42", '"abc"', "null"])
    def test_load_rejects_non_dict_top_level(self, tmp_path: Path, payload: str) -> None:
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        path = tmp_path / "assignments.json"
        path.write_text(payload, encoding="utf-8")

        with pytest.raises(MotionConfigurationError, match="格式无效"):
            repository.load()
