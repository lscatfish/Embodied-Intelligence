from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from embodied_agent.calibration.placement import (
    PlacementCorrectionStore,
    PlacementSample,
    RigidCorrection,
)
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationRepository
from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS
from embodied_agent.runtime_config import RuntimeConfigError, prepare_runtime_config
from robot_protocol.pose import RobotPose


def _pose() -> RobotPose:
    return RobotPose(x=0.3, y=-0.2, z=0.1)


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


def test_partial_runtime_root_fails_without_fallback(tmp_path: Path) -> None:
    root = tmp_path / "runtime_config"
    root.mkdir()
    (root / "waypoints.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="不完整"):
        prepare_runtime_config(root=root)


def test_invalid_manifest_schema_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config")
    paths.manifest.write_text('{"schema_version":99}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="schema_version"):
        prepare_runtime_config(root=paths.root)


def test_invalid_camera_model_fails(tmp_path: Path) -> None:
    """全局相机模型文件存在但损坏（指纹不符/格式无效）→ 校验失败（#590）。"""
    paths = prepare_runtime_config(root=tmp_path / "runtime_config")
    paths.camera_model.parent.mkdir(parents=True, exist_ok=True)
    paths.camera_model.write_text('{"schema_version":1,"revision_id":"x"}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="全局相机模型"):
        prepare_runtime_config(root=paths.root)


def test_invalid_color_profile_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config")
    profile = paths.colors / "source_area_obs.json"
    profile.write_text(
        '{"waypoint":"source_area_obs","colors":{"RED":{"samples":[{}]}}}',
        encoding="utf-8",
    )

    with pytest.raises(RuntimeConfigError, match="颜色档案"):
        prepare_runtime_config(root=paths.root)


def test_placement_evidence_hash_mismatch_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config")
    sample = _write_valid_placement_sample(paths.calibration)
    evidence_path = paths.placement_correction / sample.evidence["block"]["path"]
    evidence_path.write_bytes(b"damaged")

    with pytest.raises(RuntimeConfigError, match="放置校正证据"):
        prepare_runtime_config(root=paths.root)


def test_invalid_placement_sample_fails(tmp_path: Path) -> None:
    paths = prepare_runtime_config(root=tmp_path / "runtime_config")
    samples = paths.placement_correction / "samples"
    samples.mkdir(parents=True)
    (samples / "broken.json").write_text("{}", encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="放置校正数据"):
        prepare_runtime_config(root=paths.root)


class TestObservationStationsConfig:
    """观测站位配置（issue #550）：新根生成 / 结构校验。"""

    def test_new_root_generates_observation_stations_default(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config")

        # 新根内容契约（#582 改写为写默认模板）：点位文件即默认模板、运动分配全为默认档位
        assert json.loads(paths.waypoints.read_text(encoding="utf-8")) == DEFAULT_WAYPOINTS
        snapshot = MotionConfigurationRepository(paths.motion_assignments).load()
        assert snapshot.assignments == {action.id: action.default_profile for action in ACTION_CATALOG}
        data = json.loads(paths.observation_stations.read_text(encoding="utf-8"))
        assert data["schema_version"] == 1
        assert data["areas"]["source"] == {"main": "source_area_obs", "sub_stations": []}
        assert data["areas"]["target"] == {"main": "target_area_obs", "sub_stations": []}

    def test_invalid_observation_stations_schema_fails(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config")
        paths.observation_stations.write_text('{"schema_version": 99}', encoding="utf-8")

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            prepare_runtime_config(root=paths.root)

    def test_invalid_observation_stations_area_fails(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config")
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
            prepare_runtime_config(root=paths.root)

    def test_invalid_observation_stations_sub_format_fails(self, tmp_path: Path) -> None:
        paths = prepare_runtime_config(root=tmp_path / "runtime_config")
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
            prepare_runtime_config(root=paths.root)
