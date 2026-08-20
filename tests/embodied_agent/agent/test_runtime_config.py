from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import publish_synthetic_model  # noqa: E402

from embodied_agent.agent.tasks.observation_stations import LEGACY_SAMPLE_WAYPOINTS  # noqa: E402
from embodied_agent.calibration.camera_model_store import CameraModelStore  # noqa: E402
from embodied_agent.calibration.placement import (  # noqa: E402
    PlacementCorrectionStore,
    PlacementSample,
    RigidCorrection,
)
from embodied_agent.motion.configuration import (  # noqa: E402
    LegacyMotionProfiles,
    MotionActionId,
    MotionConfigurationRepository,
)
from embodied_agent.runtime_config import RuntimeConfigError, prepare_runtime_config  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402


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


def _write_valid_camera_model(calibration_root: Path) -> None:
    """向标定目录发布合成全局相机模型（#590 单文件，存在则须通过指纹校验）。"""
    calibration_root.mkdir(parents=True, exist_ok=True)
    store = CameraModelStore(calibration_root / "camera_model.json")
    publish_synthetic_model(store)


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
        layer_fingerprints={"camera_model": "a", "verticality": "b"},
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
    _write_valid_camera_model(legacy_calibration)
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
    # 全局相机模型单文件随标定目录整体迁移，且能通过指纹校验回读
    assert paths.camera_model.is_file()
    assert CameraModelStore(paths.camera_model).load() is not None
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


def test_invalid_camera_model_fails(tmp_path: Path) -> None:
    """全局相机模型文件存在但损坏（指纹不符/格式无效）→ 校验失败（#590）。"""
    paths = prepare_runtime_config(root=tmp_path / "runtime_config", legacy_motion=_legacy_profiles())
    paths.camera_model.parent.mkdir(parents=True, exist_ok=True)
    paths.camera_model.write_text('{"schema_version":1,"revision_id":"x"}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="全局相机模型"):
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
        for name in LEGACY_SAMPLE_WAYPOINTS:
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
        for name in LEGACY_SAMPLE_WAYPOINTS:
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
