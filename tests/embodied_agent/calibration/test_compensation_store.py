# SPDX-License-Identifier: Apache-2.0
"""放置自动补偿校正存储层（issue #265）：单层共享 yaw 经验、会话样本与恢复标记的原子持久化。

仅支持 schema v8；旧版本（v1-v7）兼容已删除（issue #569），非 v8 加载即报错。
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError

import pytest

from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from embodied_agent.calibration.compensation.core import SharedYawEstimator, ToolPushEstimator
from embodied_agent.calibration.compensation.store import (
    COMPENSATION_SCHEMA_VERSION,
    ExperienceState,
    PlacementCompensationStore,
)
from robot_protocol.compensation_math import ToolPushCorrection


@pytest.fixture
def store(tmp_path):
    return PlacementCompensationStore(calibration_root=tmp_path)


class TestExperience:
    def test_load_without_file_is_empty_state(self, store):
        state = store.load_state()
        assert state.layer_fingerprints == {}
        assert state.xy_active is True
        assert state.yaw_active is True
        assert state.estimator == SharedYawEstimator()
        assert state.tool_push_estimator == ToolPushEstimator()

    def test_save_and_load_round_trip(self, store):
        estimator, _ = SharedYawEstimator(alpha=0.4).observed(-0.8)
        fingerprints = {"source": "aaa", "tray_floor": "bbb", "tray_block_top": "ccc"}
        tool_push = ToolPushEstimator(correction=ToolPushCorrection(-0.001, 0.0005), sample_count=3)
        store.save_state(
            ExperienceState(
                fingerprints,
                True,
                False,
                estimator,
                tool_push_estimator=tool_push,
            )
        )
        state = store.load_state()
        assert state.layer_fingerprints == fingerprints
        assert state.xy_active is True
        assert state.yaw_active is False
        assert state.estimator.yaw_deg == pytest.approx(-0.8)
        assert state.estimator.sample_count == 1
        assert state.estimator.alpha == pytest.approx(0.4)
        assert state.tool_push_estimator == tool_push

    def test_v8_payload_slots_wrap_algorithm_and_state(self, store):
        """v8（issue #566，ADR 0021）：估计器两槽位为 {algorithm, state}，算法名作判别字段。"""
        estimator, _ = SharedYawEstimator(alpha=0.4).observed(-0.8)
        tool_push, _ = ToolPushEstimator().observed(ToolPushCorrection(forward_m=-0.001))
        store.save_state(ExperienceState({}, True, True, estimator, tool_push_estimator=tool_push))
        payload = json.loads(store.experience_path.read_text(encoding="utf-8"))
        assert payload["schema_version"] == COMPENSATION_SCHEMA_VERSION
        assert payload["estimator"] == {"algorithm": "ema_plain", "state": estimator.to_dict()}
        assert payload["tool_push_estimator"] == {
            "algorithm": "ema_gated",
            "state": tool_push.to_dict(),
        }

    def test_state_changes_return_new_snapshot_and_preserve_fingerprint_semantics(self):
        source = {"source": "old"}
        estimator, _ = SharedYawEstimator().observed(-0.6)
        state = ExperienceState(source, True, True, estimator)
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
        assert reset.estimator == SharedYawEstimator()
        assert reset.tool_push_estimator == ToolPushEstimator()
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

    def test_old_schema_experience_raises(self, store):
        """旧版本兼容已删除（issue #569）：合法形状的 v7 payload 加载即报错，不再迁移/清零。

        报错文案须含实际 schema_version 与处置动作（删除文件后重新学习补偿）。
        """
        store.root.mkdir(parents=True)
        payload = {
            "schema_version": 7,
            "layer_fingerprints": {"source": "aaa"},
            "xy_active": True,
            "yaw_active": True,
            "estimator": {"alpha": 0.4, "yaw_deg": -0.8, "sample_count": 5},
            "tool_push_estimator": {
                "alpha": 0.4,
                "reject_radius_m": 0.02,
                "correction": {"forward_m": -0.001, "left_m": 0.0005},
                "sample_count": 7,
            },
        }
        store.experience_path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(
            ValueError, match="不支持的放置补偿经验格式.*schema_version=7.*旧版本兼容已删除.*请删除该文件后重新学习补偿"
        ):
            store.load_state()

    def test_legacy_v1_session_marker_discarded(self, store):
        store.session_marker_path.parent.mkdir(parents=True, exist_ok=True)
        store.session_marker_path.write_text(
            json.dumps({"schema_version": 1, "session": {"stage": "running", "held": True}}), encoding="utf-8"
        )
        assert store.load_session_marker() is None
        assert not store.session_marker_path.exists()

    def test_legacy_v2_session_marker_discarded(self, store):
        store.session_marker_path.parent.mkdir(parents=True, exist_ok=True)
        store.session_marker_path.write_text(
            json.dumps({"schema_version": 2, "session": {"stage": "running", "held": True}}), encoding="utf-8"
        )
        assert store.load_session_marker() is None
        assert not store.session_marker_path.exists()

    def test_unknown_algorithm_raises(self, store):
        """未知算法名（payload 判别字段）加载时显式抛错，不静默兜底（ADR 0021）。"""
        store.root.mkdir(parents=True)
        payload = {
            "schema_version": COMPENSATION_SCHEMA_VERSION,
            "layer_fingerprints": {},
            "xy_active": True,
            "yaw_active": True,
            "estimator": {"algorithm": "no_such_algo", "state": {}},
            "tool_push_estimator": {"algorithm": "ema_gated", "state": {}},
        }
        store.experience_path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError, match="未知补偿估计算法"):
            store.load_state()


class TestBoardAnchor:
    """板位姿锚点与安全 yaw 跟随；工具推压经验不随板真实角旋转（issue #328）。"""

    @staticmethod
    def _anchor() -> dict[str, SlotObservation]:
        return {
            "T_RED": SlotObservation(x_m=0.40, y_m=-0.10, frame_angle_deg=5.0),
            "T_GREEN": SlotObservation(x_m=0.485, y_m=-0.10, frame_angle_deg=5.0),
            "T_BLUE": SlotObservation(x_m=0.57, y_m=-0.10, frame_angle_deg=5.0),
        }

    def test_anchor_and_yaw_offset_round_trip(self, store):
        estimator, _ = SharedYawEstimator().observed(0.6)
        state = ExperienceState({"source": "aaa"}, True, True, estimator).with_board_anchor(self._anchor())
        store.save_state(state)
        loaded = store.load_state()
        assert loaded.board_anchor == self._anchor()
        assert loaded.board_yaw_offset_deg == pytest.approx(0.0)
        assert loaded.estimator.yaw_deg == pytest.approx(0.6)

    def test_anchor_round_trip_with_unarchived_frame_angle(self, store):
        """未建档框角槽（frame_angle_deg=None）round-trip 保真：to_payload 落 null，from_payload 不得 float(None)（issue #849）。"""
        anchor = self._anchor()
        anchor["T_BLUE"] = SlotObservation(x_m=0.57, y_m=-0.10, frame_angle_deg=None)
        estimator, _ = SharedYawEstimator().observed(0.6)
        state = ExperienceState({"source": "aaa"}, True, True, estimator).with_board_anchor(anchor)
        store.save_state(state)
        loaded = store.load_state()
        assert loaded.board_anchor == anchor
        assert loaded.board_anchor["T_BLUE"].frame_angle_deg is None

    def test_with_board_follow_keeps_tool_push_and_accumulates_safe_yaw_source(self):
        estimator, _ = SharedYawEstimator().observed(1.5)
        tool_push = ToolPushEstimator(correction=ToolPushCorrection(forward_m=-0.002, left_m=0.001), sample_count=4)
        state = ExperienceState({}, True, True, estimator, tool_push_estimator=tool_push).with_board_anchor(
            self._anchor()
        )

        observed = {
            key: SlotObservation(x_m=slot.x_m, y_m=slot.y_m, frame_angle_deg=slot.frame_angle_deg)
            for key, slot in self._anchor().items()
        }
        transform = BoardTransform(dx_m=0.01, dy_m=0.0, rotation_deg=80.0, inlier_count=6, rms_residual_m=0.001)
        followed = state.with_board_follow(transform, observed)

        assert followed.estimator is estimator
        assert followed.tool_push_estimator is tool_push
        assert followed.board_yaw_offset_deg == pytest.approx(80.0)
        assert followed.board_anchor == observed
        # 原快照不可变
        assert state.board_yaw_offset_deg == pytest.approx(0.0)

    def test_reset_clears_anchor_and_yaw_offset(self):
        estimator, _ = SharedYawEstimator().observed(0.6)
        state = ExperienceState({}, True, True, estimator).with_board_anchor(self._anchor())
        followed = state.with_board_follow(
            BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=10.0, inlier_count=6, rms_residual_m=0.0),
            self._anchor(),
        )
        reset = followed.reset_for_current_calibration({"source": "current"})
        assert reset.board_anchor is None
        assert reset.board_yaw_offset_deg == pytest.approx(0.0)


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
