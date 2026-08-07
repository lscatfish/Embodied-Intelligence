"""运动动作目录、档案分配快照与原子持久化。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Mapping
from uuid import uuid4

from embodied_agent.robot.speed import SpeedGear, normalize_speed_gear

SCHEMA_VERSION = 1
_PROFILE_ORDER = {gear.value: index for index, gear in enumerate(SpeedGear)}


class MotionActionId(str, Enum):
    # 值为稳定配置键（历史命名，实际指向任务一场景拍照位 scene_obs），不可改
    TASK1_SCENE_OBSERVATION = "task1.task_card_observation"
    TASK1_RETURN_HOME = "task1.return_home"

    TASK2_TASK_CARD_OBSERVATION = "task2.task_card_observation"
    TASK2_SOURCE_PRIOR_SAMPLING = "task2.source_prior_sampling"
    TASK2_TARGET_PRIOR_SAMPLING = "task2.target_prior_sampling"
    TASK2_TARGET_OBSERVATION = "task2.target_observation"
    TASK2_SOURCE_OBSERVATION = "task2.source_observation"
    TASK2_PICK_APPROACH = "task2.pick_approach"
    TASK2_PICK_DESCEND = "task2.pick_descend"
    TASK2_PICK_ASCEND = "task2.pick_ascend"
    TASK2_PLACE_APPROACH = "task2.place_approach"
    TASK2_PLACE_DESCEND = "task2.place_descend"
    TASK2_PLACE_ASCEND = "task2.place_ascend"
    TASK2_TARGET_REOBSERVATION = "task2.target_reobservation"
    TASK2_RETURN_HOME = "task2.return_home"

    HOMOGRAPHY_RETURN_TO_OBSERVATION = "homography.return_to_observation"
    HOMOGRAPHY_SWEEP_MOVE = "homography.sweep_move"

    PLACEMENT_SOURCE_OBSERVATION = "placement.source_observation"
    PLACEMENT_PICK_APPROACH = "placement.pick_approach"
    PLACEMENT_PICK_DESCEND = "placement.pick_descend"
    PLACEMENT_PICK_ASCEND = "placement.pick_ascend"
    PLACEMENT_TARGET_OBSERVATION = "placement.target_observation"
    PLACEMENT_PLACE_APPROACH = "placement.place_approach"
    PLACEMENT_NEAR_TRAY = "placement.near_tray"
    PLACEMENT_TRANSLATION_JOG = "placement.translation_jog"
    PLACEMENT_ROTATION_JOG = "placement.rotation_jog"

    MANUAL_NAMED_WAYPOINT = "manual.named_waypoint"
    MANUAL_ABSOLUTE_JOINT = "manual.absolute_joint"
    MANUAL_ABSOLUTE_LINEAR = "manual.absolute_linear"
    MANUAL_RELATIVE_TRANSLATION = "manual.relative_translation"
    MANUAL_RELATIVE_ROTATION = "manual.relative_rotation"

    RECOVERY_AGENT_HOME = "recovery.agent_home"
    RECOVERY_MISSING_WAYPOINT_HOME = "recovery.missing_waypoint_home"
    RECOVERY_MANUAL_HOME = "recovery.manual_home"
    RECOVERY_PLACEMENT_RELEASE_ASCEND = "recovery.placement_release_ascend"
    RECOVERY_PLACEMENT_UNCERTAIN_ASCEND = "recovery.placement_uncertain_ascend"


@dataclass(frozen=True)
class MotionActionDefinition:
    id: str
    flow: str
    label: str
    default_profile: str
    recommended_max: str
    risk_level: str
    legacy_source: str | None = None
    legacy_fixed: str | None = None


def _action(
    action_id: MotionActionId,
    flow: str,
    label: str,
    default: str,
    recommended: str,
    risk: str,
    legacy: str | None = None,
    *,
    legacy_fixed: str | None = None,
) -> MotionActionDefinition:
    return MotionActionDefinition(action_id.value, flow, label, default, recommended, risk, legacy, legacy_fixed)


ACTION_CATALOG: tuple[MotionActionDefinition, ...] = (
    _action(
        MotionActionId.TASK1_SCENE_OBSERVATION, "task1", "前往场景拍照位", "MEDIUM", "VERY_FAST", "transit", "travel"
    ),
    _action(MotionActionId.TASK1_RETURN_HOME, "task1", "完成后回原点", "MEDIUM", "VERY_FAST", "transit", "travel"),
    _action(
        MotionActionId.TASK2_TASK_CARD_OBSERVATION,
        "task2",
        "前往任务卡观察位",
        "MEDIUM",
        "VERY_FAST",
        "transit",
        "travel",
    ),
    _action(
        MotionActionId.TASK2_SOURCE_PRIOR_SAMPLING, "task2", "物块区位置先验采样", "MEDIUM", "FAST", "precise", "travel"
    ),
    _action(
        MotionActionId.TASK2_TARGET_PRIOR_SAMPLING, "task2", "托盘区位置先验采样", "MEDIUM", "FAST", "precise", "travel"
    ),
    _action(
        MotionActionId.TASK2_TARGET_OBSERVATION, "task2", "前往托盘观察位", "MEDIUM", "VERY_FAST", "transit", "travel"
    ),
    _action(
        MotionActionId.TASK2_SOURCE_OBSERVATION, "task2", "前往物块观察位", "MEDIUM", "VERY_FAST", "transit", "travel"
    ),
    _action(MotionActionId.TASK2_PICK_APPROACH, "task2", "抓取接近", "MEDIUM", "FAST", "precise", "hover"),
    _action(MotionActionId.TASK2_PICK_DESCEND, "task2", "抓取下降", "SLOW", "MEDIUM", "contact", "descend"),
    _action(MotionActionId.TASK2_PICK_ASCEND, "task2", "持物抬升", "MEDIUM", "FAST", "precise", "ascend"),
    _action(MotionActionId.TASK2_PLACE_APPROACH, "task2", "持物前往放置悬停位", "MEDIUM", "FAST", "precise", "hover"),
    _action(MotionActionId.TASK2_PLACE_DESCEND, "task2", "放置下降", "SLOW", "MEDIUM", "contact", "descend"),
    _action(MotionActionId.TASK2_PLACE_ASCEND, "task2", "释放后抬升", "SLOW", "MEDIUM", "contact", "ascend"),
    _action(
        MotionActionId.TASK2_TARGET_REOBSERVATION,
        "task2",
        "前往托盘观察位复测",
        "MEDIUM",
        "VERY_FAST",
        "transit",
        "travel",
    ),
    _action(MotionActionId.TASK2_RETURN_HOME, "task2", "完成后回原点", "MEDIUM", "VERY_FAST", "transit", "travel"),
    _action(
        MotionActionId.HOMOGRAPHY_RETURN_TO_OBSERVATION,
        "homography",
        "Anchor 后返回观察位",
        "SLOW",
        "MEDIUM",
        "contact",
        "calibration",
    ),
    _action(
        MotionActionId.HOMOGRAPHY_SWEEP_MOVE, "homography", "网格扫点移动", "SLOW", "MEDIUM", "contact", "calibration"
    ),
    _action(
        MotionActionId.PLACEMENT_SOURCE_OBSERVATION,
        "placement",
        "前往物块观察位",
        "SLOW",
        "MEDIUM",
        "contact",
        "calibration",
    ),
    _action(MotionActionId.PLACEMENT_PICK_APPROACH, "placement", "抓取接近", "SLOW", "MEDIUM", "contact", "hover"),
    _action(MotionActionId.PLACEMENT_PICK_DESCEND, "placement", "抓取下降", "SLOW", "MEDIUM", "contact", "descend"),
    _action(MotionActionId.PLACEMENT_PICK_ASCEND, "placement", "持物抬升", "SLOW", "MEDIUM", "contact", "ascend"),
    _action(
        MotionActionId.PLACEMENT_TARGET_OBSERVATION,
        "placement",
        "持物前往托盘观察位",
        "SLOW",
        "MEDIUM",
        "contact",
        "calibration",
    ),
    _action(
        MotionActionId.PLACEMENT_PLACE_APPROACH, "placement", "持物前往放置悬停位", "SLOW", "MEDIUM", "contact", "hover"
    ),
    _action(MotionActionId.PLACEMENT_NEAR_TRAY, "placement", "持物贴近托盘", "SLOW", "MEDIUM", "contact", "descend"),
    _action(
        MotionActionId.PLACEMENT_TRANSLATION_JOG, "placement", "平移微调", "VERY_SLOW", "SLOW", "manual", "calibration"
    ),
    _action(
        MotionActionId.PLACEMENT_ROTATION_JOG, "placement", "旋转微调", "VERY_SLOW", "SLOW", "manual", "calibration"
    ),
    _action(MotionActionId.MANUAL_NAMED_WAYPOINT, "manual", "命名点位移动", "SLOW", "VERY_FAST", "transit", "travel"),
    _action(MotionActionId.MANUAL_ABSOLUTE_JOINT, "manual", "任意关节绝对移动", "SLOW", "MEDIUM", "contact", "travel"),
    _action(MotionActionId.MANUAL_ABSOLUTE_LINEAR, "manual", "任意直线绝对移动", "SLOW", "MEDIUM", "contact", "travel"),
    _action(
        MotionActionId.MANUAL_RELATIVE_TRANSLATION,
        "manual",
        "相对平移",
        "SLOW",
        "SLOW",
        "manual",
        legacy_fixed="MEDIUM",
    ),
    _action(
        MotionActionId.MANUAL_RELATIVE_ROTATION, "manual", "相对旋转", "SLOW", "SLOW", "manual", legacy_fixed="MEDIUM"
    ),
    _action(
        MotionActionId.RECOVERY_AGENT_HOME,
        "recovery",
        "Agent 停止、复位或异常后回原点",
        "SLOW",
        "MEDIUM",
        "contact",
        "travel",
    ),
    _action(
        MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        "recovery",
        "点位缺失兜底回原点",
        "SLOW",
        "MEDIUM",
        "contact",
        "travel",
    ),
    _action(MotionActionId.RECOVERY_MANUAL_HOME, "recovery", "手动回原点", "SLOW", "VERY_FAST", "transit", "travel"),
    _action(
        MotionActionId.RECOVERY_PLACEMENT_RELEASE_ASCEND,
        "recovery",
        "放置校正确认释放后抬升",
        "VERY_SLOW",
        "MEDIUM",
        "contact",
        "ascend",
    ),
    _action(
        MotionActionId.RECOVERY_PLACEMENT_UNCERTAIN_ASCEND,
        "recovery",
        "放置校正取消或持物不确定时安全抬升",
        "VERY_SLOW",
        "SLOW",
        "manual",
        "ascend",
    ),
)

ACTION_BY_ID = {action.id: action for action in ACTION_CATALOG}


@dataclass(frozen=True)
class LegacyMotionProfiles:
    hover: str
    descend: str
    ascend: str
    travel: str
    calibration: str

    def normalized(self) -> LegacyMotionProfiles:
        return LegacyMotionProfiles(**{key: normalize_speed_gear(value) for key, value in self.__dict__.items()})


@dataclass(frozen=True, order=True)
class OverrideConfirmation:
    action_id: str
    selected_profile: str
    recommended_max: str


class MotionConfigurationError(ValueError):
    """运动配置格式或内容无效。"""


class RevisionConflictError(MotionConfigurationError):
    """保存基于过期 revision。"""


class OverrideConfirmationRequiredError(MotionConfigurationError):
    """存在尚未确认的超建议上限动作。"""

    def __init__(self, action_ids: tuple[str, ...]):
        self.action_ids = action_ids
        super().__init__(f"以下动作超过建议上限且尚未确认: {', '.join(action_ids)}")


@dataclass(frozen=True)
class MotionConfigurationSnapshot:
    revision: int
    assignments: Mapping[str, str]
    confirmations: tuple[OverrideConfirmation, ...]

    def profile_for(self, action_id: MotionActionId | str) -> str:
        key = action_id.value if isinstance(action_id, MotionActionId) else action_id
        return self.assignments[key]

    def is_over_recommended(self, action_id: MotionActionId | str) -> bool:
        key = action_id.value if isinstance(action_id, MotionActionId) else action_id
        return _PROFILE_ORDER[self.assignments[key]] > _PROFILE_ORDER[ACTION_BY_ID[key].recommended_max]

    def is_override_confirmed(self, action_id: MotionActionId | str) -> bool:
        key = action_id.value if isinstance(action_id, MotionActionId) else action_id
        action = ACTION_BY_ID[key]
        selected = self.assignments[key]
        return any(
            confirmation.action_id == key
            and confirmation.selected_profile == selected
            and confirmation.recommended_max == action.recommended_max
            for confirmation in self.confirmations
        )


class MotionConfigurationRepository:
    """完整动作分配的单文件仓库；每次读取都返回不可变快照。"""

    def __init__(self, path: Path | str):
        self._path = Path(path)
        self._lock = RLock()

    @classmethod
    def create(
        cls,
        path: Path | str,
        *,
        legacy: LegacyMotionProfiles | None = None,
    ) -> MotionConfigurationRepository:
        repository = cls(path)
        if repository._path.exists():
            raise FileExistsError(f"运动配置已存在: {repository._path}")
        assignments = repository._initial_assignments(legacy)
        repository._write_document(
            {"schema_version": SCHEMA_VERSION, "revision": 1, "assignments": assignments, "confirmations": []}
        )
        return repository

    def load(self) -> MotionConfigurationSnapshot:
        with self._lock:
            return self._snapshot_from_document(self._migrate_if_needed(self._read_document()))

    def save(
        self,
        assignments: Mapping[str, str],
        *,
        expected_revision: int,
        confirmations: tuple[OverrideConfirmation, ...] = (),
    ) -> MotionConfigurationSnapshot:
        with self._lock:
            current = self._snapshot_from_document(self._migrate_if_needed(self._read_document()))
            if current.revision != expected_revision:
                raise RevisionConflictError(f"配置版本冲突: expected={expected_revision}, current={current.revision}")
            normalized = self._validate_assignments(assignments)
            accepted = self._valid_confirmations(current.confirmations, normalized)
            accepted.update(self._valid_confirmations(confirmations, normalized))
            missing = tuple(
                action.id
                for action in ACTION_CATALOG
                if _PROFILE_ORDER[normalized[action.id]] > _PROFILE_ORDER[action.recommended_max]
                and OverrideConfirmation(action.id, normalized[action.id], action.recommended_max) not in accepted
            )
            if missing:
                raise OverrideConfirmationRequiredError(missing)
            serialized_confirmations = [
                {
                    "action_id": confirmation.action_id,
                    "selected_profile": confirmation.selected_profile,
                    "recommended_max": confirmation.recommended_max,
                }
                for confirmation in sorted(accepted)
            ]
            document = {
                "schema_version": SCHEMA_VERSION,
                "revision": current.revision + 1,
                "assignments": normalized,
                "confirmations": serialized_confirmations,
            }
            self._write_document(document)
            return self._snapshot_from_document(document)

    @staticmethod
    def _initial_assignments(legacy: LegacyMotionProfiles | None) -> dict[str, str]:
        if legacy is None:
            return {action.id: action.default_profile for action in ACTION_CATALOG}
        normalized = legacy.normalized()
        values = normalized.__dict__
        return {
            action.id: action.legacy_fixed or values[action.legacy_source]
            if action.legacy_source
            else action.legacy_fixed or action.default_profile
            for action in ACTION_CATALOG
        }

    @staticmethod
    def _validate_assignments(assignments: Mapping[str, str]) -> dict[str, str]:
        expected = set(ACTION_BY_ID)
        actual = set(assignments)
        if actual != expected:
            missing = sorted(expected - actual)
            unknown = sorted(actual - expected)
            raise MotionConfigurationError(f"动作配置不完整: missing={missing}, unknown={unknown}")
        try:
            return {action.id: normalize_speed_gear(assignments[action.id]) for action in ACTION_CATALOG}
        except ValueError as exc:
            raise MotionConfigurationError(str(exc)) from exc

    @staticmethod
    def _valid_confirmations(
        confirmations: tuple[OverrideConfirmation, ...], assignments: Mapping[str, str]
    ) -> set[OverrideConfirmation]:
        valid: set[OverrideConfirmation] = set()
        for confirmation in confirmations:
            action = ACTION_BY_ID.get(confirmation.action_id)
            if action is None:
                continue
            selected = assignments[action.id]
            if confirmation.selected_profile == selected and confirmation.recommended_max == action.recommended_max:
                valid.add(OverrideConfirmation(action.id, selected, action.recommended_max))
        return valid

    def _migrate_if_needed(self, document: dict) -> dict:
        """动作目录变更后的一次性迁移：丢弃目录外旧键、补齐目录内缺失键并落盘。

        现场文件在目录收缩后可能仍含旧动作键（如 color_debug.*）。迁移保留目录内
        键的现场档案值、以默认值补齐缺失键、丢弃指向目录外动作的陈旧确认、推进
        revision 并原子重写。落盘前先校验键集与档位值合法性：非法档案不迁移、不
        落盘，直接交上层校验报错，现场文件保持不变。
        """
        assignments = document.get("assignments")
        revision = document.get("revision")
        if not isinstance(assignments, dict) or not isinstance(revision, int):
            return document
        if set(assignments) == set(ACTION_BY_ID):
            return document
        migrated = {action.id: assignments.get(action.id, action.default_profile) for action in ACTION_CATALOG}
        self._validate_assignments(migrated)
        confirmations = []
        for confirmation in document.get("confirmations", []):
            action_id = confirmation.get("action_id") if isinstance(confirmation, dict) else None
            if action_id is not None and action_id not in ACTION_BY_ID:
                continue
            confirmations.append(confirmation)
        migrated_document = {
            **document,
            "revision": revision + 1,
            "assignments": migrated,
            "confirmations": confirmations,
        }
        self._write_document(migrated_document)
        return migrated_document

    def _read_document(self) -> dict:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MotionConfigurationError(f"无法读取运动配置: {self._path}") from exc
        if data.get("schema_version") != SCHEMA_VERSION:
            raise MotionConfigurationError(f"不支持的运动配置 schema_version: {data.get('schema_version')}")
        return data

    def _snapshot_from_document(self, data: dict) -> MotionConfigurationSnapshot:
        try:
            revision = data["revision"]
            assignments = self._validate_assignments(data["assignments"])
            confirmations = tuple(OverrideConfirmation(**item) for item in data.get("confirmations", []))
        except (KeyError, TypeError, ValueError) as exc:
            raise MotionConfigurationError(f"运动配置格式无效: {self._path}") from exc
        if not isinstance(revision, int) or revision < 1:
            raise MotionConfigurationError(f"运动配置 revision 无效: {revision!r}")
        valid = self._valid_confirmations(confirmations, assignments)
        return MotionConfigurationSnapshot(
            revision=revision,
            assignments=MappingProxyType(assignments),
            confirmations=tuple(sorted(valid)),
        )

    def _write_document(self, document: dict) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            read_back = json.loads(temporary.read_text(encoding="utf-8"))
            self._snapshot_from_document(read_back)
            temporary.replace(self._path)
        finally:
            temporary.unlink(missing_ok=True)


__all__ = [
    "ACTION_BY_ID",
    "ACTION_CATALOG",
    "LegacyMotionProfiles",
    "MotionActionId",
    "MotionConfigurationError",
    "MotionConfigurationRepository",
    "MotionConfigurationSnapshot",
    "OverrideConfirmation",
    "OverrideConfirmationRequiredError",
    "RevisionConflictError",
]
