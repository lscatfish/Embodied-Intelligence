from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodied_agent.motion.configuration import LegacyMotionProfiles, MotionActionId, MotionConfigurationRepository
from embodied_agent.runtime_config import RuntimeConfigError, prepare_runtime_config


def _legacy_profiles() -> LegacyMotionProfiles:
    return LegacyMotionProfiles(
        hover="FAST",
        descend="VERY_SLOW",
        ascend="SLOW",
        travel="VERY_FAST",
        calibration="MEDIUM",
    )


def test_missing_runtime_root_migrates_complete_site_configuration(tmp_path: Path) -> None:
    legacy_waypoints = tmp_path / "data" / "waypoints.json"
    legacy_waypoints.parent.mkdir(parents=True)
    legacy_waypoints.write_text('{"home":{"x":1}}', encoding="utf-8")
    legacy_calibration = tmp_path / "calibration_data"
    evidence = legacy_calibration / "placement_correction" / "evidence" / "sample.jpeg"
    evidence.parent.mkdir(parents=True)
    evidence.write_bytes(b"evidence")
    homography = legacy_calibration / "homography" / "source_area_obs" / "default.json"
    homography.parent.mkdir(parents=True)
    homography.write_text('{"schema_version":2}', encoding="utf-8")

    paths = prepare_runtime_config(
        root=tmp_path / "runtime_config",
        legacy_waypoints=legacy_waypoints,
        legacy_calibration=legacy_calibration,
        legacy_motion=_legacy_profiles(),
    )

    assert paths.waypoints.read_text(encoding="utf-8") == '{"home":{"x":1}}'
    assert (paths.calibration / "placement_correction" / "evidence" / "sample.jpeg").read_bytes() == b"evidence"
    assert (paths.calibration / "homography" / "source_area_obs" / "default.json").is_file()
    assert legacy_waypoints.is_file()
    assert evidence.is_file()
    snapshot = MotionConfigurationRepository(paths.motion_assignments).load()
    assert snapshot.profile_for(MotionActionId.TASK2_PICK_APPROACH) == "FAST"
    assert json.loads(paths.manifest.read_text(encoding="utf-8"))["schema_version"] == 1


def test_existing_runtime_root_never_reads_legacy_data(tmp_path: Path) -> None:
    root = tmp_path / "runtime_config"
    paths = prepare_runtime_config(root=root, legacy_motion=_legacy_profiles())
    paths.waypoints.write_text('{"source":"new"}', encoding="utf-8")
    legacy_waypoints = tmp_path / "data" / "waypoints.json"
    legacy_waypoints.parent.mkdir(parents=True)
    legacy_waypoints.write_text('{"source":"legacy"}', encoding="utf-8")

    loaded = prepare_runtime_config(
        root=root,
        legacy_waypoints=legacy_waypoints,
        legacy_motion=LegacyMotionProfiles("SLOW", "SLOW", "SLOW", "SLOW", "SLOW"),
    )

    assert loaded.waypoints.read_text(encoding="utf-8") == '{"source":"new"}'
    assert MotionConfigurationRepository(loaded.motion_assignments).load().profile_for(
        MotionActionId.TASK2_PICK_APPROACH
    ) == "FAST"


def test_partial_runtime_root_fails_without_fallback(tmp_path: Path) -> None:
    root = tmp_path / "runtime_config"
    root.mkdir()
    (root / "waypoints.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="不完整"):
        prepare_runtime_config(root=root, legacy_motion=_legacy_profiles())


def test_invalid_manifest_schema_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
    paths.manifest.write_text('{"schema_version":99}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="schema_version"):
        prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())
