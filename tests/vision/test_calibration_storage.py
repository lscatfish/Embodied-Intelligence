"""顶级标定目录的一次性迁移与旧数据清理。"""

from __future__ import annotations

import json

import pytest

from embodied_agent.calibration.placement import PlacementCorrectionStore
from embodied_agent.calibration.storage import migrate_calibration_storage


def _color_profile(waypoint: str = "source_area_obs") -> dict:
    return {
        "waypoint": waypoint,
        "colors": {
            "RED": {
                "samples": [
                    {
                        "ranges": [{"H": [0, 5], "S": [100, 255], "V": [80, 255]}],
                        "area": 1000.0,
                        "median_hsv": [2, 200, 180],
                    }
                ]
            }
        },
    }


def test_migration_moves_valid_colors_and_removes_only_obsolete_calibration_data(tmp_path):
    old = tmp_path / "data" / "calibration"
    colors = old / "colors"
    colors.mkdir(parents=True)
    (colors / "source_area_obs.json").write_text(json.dumps(_color_profile()), encoding="utf-8")
    (colors / "source_area_obs.json.bak").write_text(json.dumps(_color_profile()), encoding="utf-8")
    (old / "homography" / "source_area_obs").mkdir(parents=True)
    (old / "homography" / "source_area_obs" / "default.json").write_text("{}", encoding="utf-8")
    (old / "samples.json").write_text("[]", encoding="utf-8")
    (old / "offset.json").write_text("{}", encoding="utf-8")
    unrelated = tmp_path / "data" / "images" / "keep.jpg"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"keep")

    result = migrate_calibration_storage(workspace_root=tmp_path)

    destination = tmp_path / "calibration_data" / "colors" / "source_area_obs.json"
    assert json.loads(destination.read_text(encoding="utf-8")) == _color_profile()
    assert json.loads((tmp_path / "calibration_data" / "colors" / "source_area_obs.json.bak").read_text(encoding="utf-8")) == _color_profile()
    assert not colors.exists()
    assert not (old / "homography").exists()
    assert not (old / "samples.json").exists()
    assert not (old / "offset.json").exists()
    assert unrelated.read_bytes() == b"keep"
    assert result["colors_migrated"] == 2


def test_invalid_color_profile_aborts_before_deleting_old_data(tmp_path):
    old = tmp_path / "data" / "calibration"
    colors = old / "colors"
    colors.mkdir(parents=True)
    invalid = colors / "source_area_obs.json"
    invalid.write_text('{"waypoint":"source_area_obs","colors":{"RED":{"samples":"bad"}}}', encoding="utf-8")
    legacy_homography = old / "homography" / "keep.json"
    legacy_homography.parent.mkdir(parents=True)
    legacy_homography.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="颜色档案"):
        migrate_calibration_storage(workspace_root=tmp_path)

    assert invalid.exists()
    assert legacy_homography.exists()
    assert not (tmp_path / "calibration_data" / "colors" / "source_area_obs.json").exists()


def test_unknown_color_directory_entry_aborts_without_deleting_it(tmp_path):
    colors = tmp_path / "data" / "calibration" / "colors"
    colors.mkdir(parents=True)
    unknown = colors / "operator-note.txt"
    unknown.write_text("keep", encoding="utf-8")

    with pytest.raises(ValueError, match="未知条目"):
        migrate_calibration_storage(workspace_root=tmp_path)

    assert unknown.read_text(encoding="utf-8") == "keep"


def test_migration_is_idempotent_after_old_location_is_gone(tmp_path):
    first = migrate_calibration_storage(workspace_root=tmp_path)
    second = migrate_calibration_storage(workspace_root=tmp_path)

    assert first == second == {"colors_migrated": 0, "obsolete_removed": 0}


def test_unfinished_session_marker_survives_restart_until_explicit_clear(tmp_path):
    store = PlacementCorrectionStore(tmp_path)
    store.save_session_marker({"stage": "manual", "held": True})

    restarted = PlacementCorrectionStore(tmp_path)
    assert restarted.load_session_marker() == {"stage": "manual", "held": True}
    restarted.clear_session_marker()
    assert restarted.load_session_marker() is None
