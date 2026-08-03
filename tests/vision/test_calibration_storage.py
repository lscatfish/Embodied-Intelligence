"""统一现场配置根迁移与放置会话标记。"""

from __future__ import annotations

import json

import numpy as np

from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
from embodied_agent.calibration.placement import PlacementCorrectionStore
from embodied_agent.calibration.storage import migrate_calibration_storage
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.opencv.homography import HomographyModel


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


def test_migration_copies_legacy_calibration_without_deleting_sources(tmp_path):
    old = tmp_path / "calibration_data"
    colors = old / "colors"
    colors.mkdir(parents=True)
    (colors / "source_area_obs.json").write_text(json.dumps(_color_profile()), encoding="utf-8")
    (colors / "source_area_obs.json.bak").write_text(json.dumps(_color_profile()), encoding="utf-8")
    HomographyCatalog(old / "homography").publish(
        LayerDraft(
            ref=LayerRef(LayerScope("source_area_obs"), "default"),
            model=HomographyModel.from_matrix(np.eye(3), reprojection_error=0.2, point_count=4),
            anchor_z=0.01,
            calibration_pose=RobotPose(x=0.3, y=-0.2, z=0.1),
        )
    )
    (old / "samples.json").write_text("[]", encoding="utf-8")
    (old / "offset.json").write_text("{}", encoding="utf-8")
    result = migrate_calibration_storage(workspace_root=tmp_path)

    destination = tmp_path / "runtime_config" / "calibration" / "colors" / "source_area_obs.json"
    assert json.loads(destination.read_text(encoding="utf-8")) == _color_profile()
    assert json.loads(
        (tmp_path / "runtime_config" / "calibration" / "colors" / "source_area_obs.json.bak").read_text(
            encoding="utf-8"
        )
    ) == _color_profile()
    assert colors.is_dir()
    assert (old / "homography" / "source_area_obs" / "default.json").is_file()
    assert (old / "samples.json").is_file()
    assert (old / "offset.json").is_file()
    assert result == {"runtime_config_created": 1}


def test_migration_is_idempotent_after_runtime_root_exists(tmp_path):
    first = migrate_calibration_storage(workspace_root=tmp_path)
    second = migrate_calibration_storage(workspace_root=tmp_path)

    assert first == {"runtime_config_created": 1}
    assert second == {"runtime_config_created": 0}


def test_unfinished_session_marker_survives_restart_until_explicit_clear(tmp_path):
    store = PlacementCorrectionStore(tmp_path)
    store.save_session_marker({"stage": "manual", "held": True})

    restarted = PlacementCorrectionStore(tmp_path)
    assert restarted.load_session_marker() == {"stage": "manual", "held": True}
    restarted.clear_session_marker()
    assert restarted.load_session_marker() is None
