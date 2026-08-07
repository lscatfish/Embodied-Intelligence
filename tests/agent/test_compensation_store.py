"""放置自动补偿校正存储层（issue #265）：双层经验、会话样本与恢复标记的原子持久化。"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError

import pytest

from embodied_agent.calibration.compensation import CompensationDeviation, CompensationEstimator
from embodied_agent.calibration.compensation_store import (
    COMPENSATION_SCHEMA_VERSION,
    ExperienceState,
    PlacementCompensationStore,
)


@pytest.fixture
def store(tmp_path):
    return PlacementCompensationStore(calibration_root=tmp_path)


class TestExperience:
    def test_load_without_file_is_empty_state(self, store):
        state = store.load_state()
        assert state.layer_fingerprints == {}
        assert state.global_active is True
        assert state.tray_active is True
        assert state.xy_active is True
        assert state.yaw_active is True
        assert state.estimator.global_deviation() == CompensationDeviation()

    def test_save_and_load_round_trip(self, store):
        estimator = CompensationEstimator(tray_alpha=0.4)
        estimator.observe("T_RED", CompensationDeviation(dx_m=-0.002, dy_m=0.001, yaw_deg=-0.8))
        fingerprints = {"source": "aaa", "tray_floor": "bbb", "tray_block_top": "ccc"}
        store.save_state(ExperienceState(fingerprints, True, False, True, False, estimator))
        state = store.load_state()
        assert state.layer_fingerprints == fingerprints
        assert state.global_active is True
        assert state.tray_active is False
        assert state.xy_active is True
        assert state.yaw_active is False
        assert state.estimator.combined("T_RED") == estimator.combined("T_RED")
        assert state.estimator.tray_alpha == pytest.approx(0.4)

    def test_state_changes_return_new_snapshot_and_preserve_fingerprint_semantics(self):
        source = {"source": "old"}
        estimator = CompensationEstimator()
        estimator.observe("T_RED", CompensationDeviation(dx_m=-0.002))
        state = ExperienceState(source, True, True, True, True, estimator)
        source["source"] = "mutated"

        toggled = state.with_activation(yaw_active=False)
        checkpoint = toggled.for_session_checkpoint({"source": "session"})
        reset = checkpoint.reset_for_current_calibration({"source": "current"})

        assert state.layer_fingerprints == {"source": "old"}
        assert toggled.layer_fingerprints == state.layer_fingerprints
        assert toggled.yaw_active is False
        assert state.yaw_active is True
        assert checkpoint.layer_fingerprints == {"source": "session"}
        assert checkpoint.estimator is estimator
        assert reset.layer_fingerprints == {"source": "current"}
        assert reset.yaw_active is False
        assert reset.estimator.global_deviation() == CompensationDeviation()
        with pytest.raises(FrozenInstanceError):
            state.yaw_active = False

    def test_corrupt_file_raises(self, store):
        store.experience_path.parent.mkdir(parents=True, exist_ok=True)
        store.experience_path.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError):
            store.load_state()

    def test_unknown_schema_raises(self, store):
        store.save_state(ExperienceState.empty())
        data = json.loads(store.experience_path.read_text(encoding="utf-8"))
        data["schema_version"] = COMPENSATION_SCHEMA_VERSION + 1
        store.experience_path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ValueError):
            store.load_state()

    def test_legacy_v1_experience_auto_cleared(self, store):
        """v1 经验（旧 yaw 语义，已实锤污染）加载时自动备份并清零，不进入反馈回路（issue #268）。"""
        store.experience_path.parent.mkdir(parents=True, exist_ok=True)
        legacy = {
            "schema_version": 1,
            "layer_fingerprints": {"source": "aaa"},
            "global_active": True,
            "tray_active": True,
            "estimator": {
                "tray_alpha": 0.5,
                "reject_radius_m": 0.02,
                "trays": {"T_BLUE": {"dx_m": -0.0002, "dy_m": -0.0007, "yaw_deg": 19.4}},
            },
        }
        store.experience_path.write_text(json.dumps(legacy), encoding="utf-8")
        state = store.load_state()
        assert state.estimator.global_deviation() == CompensationDeviation()
        assert state.layer_fingerprints == {}
        assert not store.experience_path.exists()
        backups = list(store.root.glob("experience.v1.*.bak"))
        assert len(backups) == 1

    def test_legacy_v1_session_marker_discarded(self, store):
        store.session_marker_path.parent.mkdir(parents=True, exist_ok=True)
        store.session_marker_path.write_text(
            json.dumps({"schema_version": 1, "session": {"stage": "running", "held": True}}), encoding="utf-8"
        )
        assert store.load_session_marker() is None
        assert not store.session_marker_path.exists()

    def test_legacy_v2_experience_auto_cleared(self, store):
        """v2 经验（yaw 施加方向实锤反转，issue #272）加载时自动备份并清零，不进反馈回路。"""
        store.experience_path.parent.mkdir(parents=True, exist_ok=True)
        legacy = {
            "schema_version": 2,
            "layer_fingerprints": {"source": "aaa"},
            "global_active": True,
            "tray_active": True,
            "estimator": {
                "tray_alpha": 0.5,
                "reject_radius_m": 0.02,
                "trays": {"T_BLUE": {"dx_m": -0.0002, "dy_m": -0.0007, "yaw_deg": 3.9}},
            },
        }
        store.experience_path.write_text(json.dumps(legacy), encoding="utf-8")
        state = store.load_state()
        assert state.estimator.global_deviation() == CompensationDeviation()
        assert state.layer_fingerprints == {}
        assert not store.experience_path.exists()
        backups = list(store.root.glob("experience.v2.*.bak"))
        assert len(backups) == 1

    def test_legacy_v2_session_marker_discarded(self, store):
        store.session_marker_path.parent.mkdir(parents=True, exist_ok=True)
        store.session_marker_path.write_text(
            json.dumps({"schema_version": 2, "session": {"stage": "running", "held": True}}), encoding="utf-8"
        )
        assert store.load_session_marker() is None
        assert not store.session_marker_path.exists()


class TestSessionData:
    def test_new_session_dir_unique_and_timestamped(self, store):
        first = store.new_session_dir()
        second = store.new_session_dir()
        assert first != second
        assert first.is_dir() and second.is_dir()
        assert first.parent == store.sessions_dir

    def test_session_payload_atomic_round_trip(self, store):
        session_dir = store.new_session_dir()
        payload = {"rounds": 1, "samples": [{"dx_mm": 0.5}]}
        store.save_session_payload(session_dir, payload)
        restored = json.loads((session_dir / "samples.json").read_text(encoding="utf-8"))
        assert restored == payload

    def test_copy_image_returns_relative_name(self, store, tmp_path):
        source = tmp_path / "capture.jpg"
        source.write_bytes(b"fake-image")
        session_dir = store.new_session_dir()
        name = store.copy_image(session_dir, str(source), "r01_into_tray.jpg")
        assert name == "r01_into_tray.jpg"
        assert (session_dir / name).read_bytes() == b"fake-image"


class TestSessionMarker:
    def test_marker_round_trip_and_clear(self, store):
        assert store.load_session_marker() is None
        store.save_session_marker({"stage": "automatic", "held": True})
        marker = store.load_session_marker()
        assert marker == {"stage": "automatic", "held": True}
        store.clear_session_marker()
        assert store.load_session_marker() is None
