from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
from embodied_agent.calibration.placement import PlacementCorrectionStore, PlacementSample, RigidCorrection
from embodied_agent.motion.configuration import LegacyMotionProfiles, MotionActionId, MotionConfigurationRepository
from embodied_agent.runtime_config import RuntimeConfigError, prepare_runtime_config
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample
from embodied_agent.vision.opencv.homography import HomographyModel
from robot_protocol.pose import RobotPose


def _legacy_profiles() -> LegacyMotionProfiles:
    return LegacyMotionProfiles(
        hover="FAST",
        descend="VERY_SLOW",
        ascend="SLOW",
        travel="VERY_FAST",
        calibration="MEDIUM",
    )


def _pose() -> RobotPose:
    return RobotPose(x=0.3, y=-0.2, z=0.1)


def _write_valid_homography(calibration_root: Path) -> None:
    HomographyCatalog(calibration_root / "homography").publish(
        LayerDraft(
            ref=LayerRef(LayerScope("source_area_obs"), "default"),
            model=HomographyModel.from_matrix(np.eye(3), reprojection_error=0.2, point_count=4),
            anchor_z=0.01,
            calibration_pose=_pose(),
        )
    )


def _write_valid_color_profile(calibration_root: Path) -> None:
    ColorProfileStore(calibration_root / "colors").add_sample(
        "source_area_obs",
        "RED",
        ColorSample(ranges=[{"H": (0, 5), "S": (150, 255), "V": (80, 200)}], area=30000),
    )


def _write_valid_placement_sample(calibration_root: Path) -> PlacementSample:
    store = PlacementCorrectionStore(calibration_root)
    sample = PlacementSample.create(
        block_color="RED",
        tray_color="BLUE",
        layer_fingerprints={"source": "a", "tray_floor": "b", "tray_block_top": "c"},
        raw_pose=_pose(),
        approach_pose=_pose(),
        actual_pose=_pose(),
        correction=RigidCorrection(),
        abnormal=False,
        active=True,
        evidence={},
    )
    evidence = {}
    store.evidence_dir.mkdir(parents=True)
    for kind in ("block", "tray"):
        path = store.evidence_dir / f"{sample.id}_{kind}.jpeg"
        path.write_bytes(f"{kind}-evidence".encode())
        evidence[kind] = {
            "path": path.relative_to(store.root).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
    sample = replace(sample, evidence=evidence)
    store.save_sample(sample)
    return sample


def test_missing_runtime_root_migrates_complete_site_configuration(tmp_path: Path) -> None:
    legacy_waypoints = tmp_path / "data" / "waypoints.json"
    legacy_waypoints.parent.mkdir(parents=True)
    legacy_waypoints.write_text('{"home":{"x":1}}', encoding="utf-8")
    legacy_calibration = tmp_path / "calibration_data"
    _write_valid_color_profile(legacy_calibration)
    _write_valid_homography(legacy_calibration)
    sample = _write_valid_placement_sample(legacy_calibration)

    paths = prepare_runtime_config(
        root=tmp_path / "runtime_config",
        legacy_waypoints=legacy_waypoints,
        legacy_calibration=legacy_calibration,
        legacy_motion=_legacy_profiles(),
    )

    assert paths.waypoints.read_text(encoding="utf-8") == '{"home":{"x":1}}'
    migrated_samples = PlacementCorrectionStore(paths.calibration).load_samples()
    assert migrated_samples == [sample]
    assert ColorProfileStore(paths.colors).list_samples("source_area_obs", "RED")
    assert (paths.calibration / "homography" / "source_area_obs" / "default.json").is_file()
    assert legacy_waypoints.is_file()
    assert (legacy_calibration / "placement_correction" / "evidence" / f"{sample.id}_block.jpeg").is_file()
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
    assert (
        MotionConfigurationRepository(loaded.motion_assignments).load().profile_for(MotionActionId.TASK2_PICK_APPROACH)
        == "FAST"
    )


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


def test_invalid_homography_layer_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
    layer = paths.homography / "source_area_obs" / "broken.json"
    layer.parent.mkdir(parents=True)
    layer.write_text('{"schema_version":2}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="Homography"):
        prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())


def test_invalid_color_profile_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
    profile = paths.colors / "source_area_obs.json"
    profile.write_text(
        '{"waypoint":"source_area_obs","colors":{"RED":{"samples":[{}]}}}',
        encoding="utf-8",
    )

    with pytest.raises(RuntimeConfigError, match="颜色档案"):
        prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())


def test_placement_evidence_hash_mismatch_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
    sample = _write_valid_placement_sample(paths.calibration)
    evidence_path = paths.placement_correction / sample.evidence["block"]["path"]
    evidence_path.write_bytes(b"damaged")

    with pytest.raises(RuntimeConfigError, match="放置校正证据"):
        prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())


def test_invalid_placement_sample_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
    samples = paths.placement_correction / "samples"
    samples.mkdir(parents=True)
    (samples / "broken.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="放置校正数据"):
        prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())


_LEGACY_SAMPLE_WAYPOINTS = ("source_area_left", "source_area_right", "target_area_left", "target_area_right")


class TestObservationStationsConfig:
    """观测站位配置（issue #550）：新根生成 / 旧根迁移 / 结构校验。"""

    def test_new_root_generates_observation_stations_default(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())

        data = json.loads(paths.observation_stations.read_text(encoding="utf-8"))
        assert data["schema_version"] == 1
        assert data["areas"]["source"] == {"main": "source_area_obs", "sub_stations": []}
        assert data["areas"]["target"] == {"main": "target_area_obs", "sub_stations": []}

    def test_existing_root_without_stations_migrates_and_strips_legacy(self, tmp_path: Path) -> None:
        root = tmp_path / "runtime_config"
        paths = prepare_runtime_config(root=root, legacy_motion=_legacy_profiles())
        # 模拟旧根：stations 文件缺失 + waypoints.json 残留 4 个遗留斜采样位
        paths.observation_stations.unlink()
        waypoints = json.loads(paths.waypoints.read_text(encoding="utf-8"))
        for name in _LEGACY_SAMPLE_WAYPOINTS:
            waypoints[name] = {
                "x": 0.1,
                "y": 0.2,
                "z": 0.3,
                "qw": 1.0,
                "qx": 0.0,
                "qy": 0.0,
                "qz": 0.0,
                "note": "遗留斜采样位",
                "pinned": False,
            }
        paths.waypoints.write_text(json.dumps(waypoints, ensure_ascii=False, indent=2), encoding="utf-8")

        loaded = prepare_runtime_config(root=root, legacy_motion=_legacy_profiles())

        migrated = json.loads(loaded.observation_stations.read_text(encoding="utf-8"))
        assert migrated["areas"]["source"]["sub_stations"] == []
        remaining = json.loads(loaded.waypoints.read_text(encoding="utf-8"))
        for name in _LEGACY_SAMPLE_WAYPOINTS:
            assert name not in remaining

    def test_existing_root_with_stations_keeps_user_waypoints(self, tmp_path: Path) -> None:
        """stations 文件已存在：迁移不碰 waypoints.json（4 个名字若再出现即用户自建）。"""
        root = tmp_path / "runtime_config"
        paths = prepare_runtime_config(root=root, legacy_motion=_legacy_profiles())
        waypoints = json.loads(paths.waypoints.read_text(encoding="utf-8"))
        waypoints["source_area_left"] = {"x": 0.1, "note": "用户自建", "pinned": False}
        paths.waypoints.write_text(json.dumps(waypoints, ensure_ascii=False, indent=2), encoding="utf-8")

        loaded = prepare_runtime_config(root=root, legacy_motion=_legacy_profiles())

        remaining = json.loads(loaded.waypoints.read_text(encoding="utf-8"))
        assert "source_area_left" in remaining

    def test_invalid_observation_stations_schema_fails(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
        paths.observation_stations.write_text('{"schema_version": 99}', encoding="utf-8")

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())

    def test_invalid_observation_stations_area_fails(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
        paths.observation_stations.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "areas": {"source": {"main": "source_area_obs", "sub_stations": []}},
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())

    def test_invalid_observation_stations_sub_format_fails(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
        paths.observation_stations.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "areas": {
                        "source": {"main": "source_area_obs", "sub_stations": "bad"},
                        "target": {"main": "target_area_obs", "sub_stations": []},
                    },
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            prepare_runtime_config(root=paths.root, legacy_motion=_legacy_profiles())
