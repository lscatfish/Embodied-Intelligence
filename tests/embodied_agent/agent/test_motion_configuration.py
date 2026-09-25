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
        # 2026-09-25 现场裁决：斜角自检平移段默认 FAST（舞步墙钟大头，用户确认提速
        # 无碍；旋转段仍 MEDIUM）——唯一超出「默认 ≤MEDIUM」保守约定的动作
        assert action.default_profile in {"VERY_SLOW", "SLOW", "MEDIUM"} or (
            action.id == "homography.self_check_move" and action.default_profile == "FAST"
        )
        assert action.recommended_max in {"SLOW", "MEDIUM", "FAST", "VERY_FAST"}

    assert counts == {
        "task1": 2,
        "task2": 13,
        "homography": 5,
        "placement": 9,
        "manual": 5,
        "recovery": 5,
    }
    assert len({action.id for action in ACTION_CATALOG}) == 39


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


class TestAtomicPersist:
    """运动配置落盘原子化（issue #1032）：_write_document 收敛到 atomic_io 共享原子写原语。

    原子写排版固定为 sort_keys + 尾随换行（atomic_io 全仓单一事实），断电位只留完整旧文件
    或完整新文件，不留半截 JSON；本组测试锁定该落盘形态（原子写路径唯一可观测面），不锁
    业务语义字节。assignments.json 现场文件按解析语义消费（json.loads + ACTION_CATALOG 归一），
    无字节级/键序消费方，故 sort_keys 布局变化零消费方影响。
    """

    def test_create_writes_sorted_keys_with_trailing_newline(self, tmp_path: Path) -> None:
        """首建经原子写：顶层键按 sort_keys 落盘 + 尾随换行（先证伪：自建写保插入序）。"""
        path = tmp_path / "assignments.json"
        MotionConfigurationRepository.create(path)

        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        assert list(data.keys()) == sorted(data.keys())
        assert raw.endswith("\n")

    def test_save_writes_sorted_keys_with_trailing_newline(self, tmp_path: Path) -> None:
        """保存经原子写：顶层键按 sort_keys 落盘 + 尾随换行（先证伪：自建写保插入序）。"""
        path = tmp_path / "assignments.json"
        repository = MotionConfigurationRepository.create(path)
        current = repository.load()
        repository.save(current.assignments, expected_revision=current.revision)

        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        assert list(data.keys()) == sorted(data.keys())
        assert raw.endswith("\n")

    def test_save_roundtrip_matches_committed_document(self, tmp_path: Path) -> None:
        """写后回读等值：落盘内容与 save 提交的文档逐值一致（损坏当场知道）。"""
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        current = repository.load()
        assignments = dict(current.assignments)
        action_id = MotionActionId.TASK2_PICK_DESCEND.value
        assignments[action_id] = "FAST"
        repository.save(
            assignments,
            expected_revision=current.revision,
            confirmations=(
                OverrideConfirmation(action_id=action_id, selected_profile="FAST", recommended_max="MEDIUM"),
            ),
        )

        persisted = json.loads((tmp_path / "assignments.json").read_text(encoding="utf-8"))
        assert persisted["revision"] == current.revision + 1
        assert persisted["assignments"] == assignments
        assert persisted["confirmations"] == [
            {"action_id": action_id, "selected_profile": "FAST", "recommended_max": "MEDIUM"}
        ]

    def test_create_and_save_leave_no_temporary_files(self, tmp_path: Path) -> None:
        """原子写清理：首建与保存后目录无残留临时文件。"""
        path = tmp_path / "assignments.json"
        MotionConfigurationRepository.create(path)
        repository = MotionConfigurationRepository(path)
        current = repository.load()
        repository.save(current.assignments, expected_revision=current.revision)

        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
