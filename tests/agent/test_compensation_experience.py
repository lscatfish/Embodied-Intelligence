"""补偿经验状态管家（issue #308）：prepare → persist → publish 铁律的 interface 测试。

铁律：任何领域变更先构造新快照、原子持久化成功后才一次性发布；持久化失败时
旧快照继续生效——内存真相与落盘真相任何时刻都是同一本账。
"""

from __future__ import annotations

import asyncio

import pytest

from embodied_agent.calibration.board_pose import BoardTransform, SlotObservation
from embodied_agent.calibration.compensation import (
    CompensationDeviation,
    CompensationEstimator,
    ToolPushCorrection,
)
from embodied_agent.calibration.compensation_experience import CompensationExperience
from embodied_agent.calibration.compensation_store import ExperienceState, PlacementCompensationStore

FINGERPRINTS = {"source": "fp_s", "tray_floor": "fp_f", "tray_block_top": "fp_t"}


@pytest.fixture
def store(tmp_path):
    return PlacementCompensationStore(calibration_root=tmp_path)


@pytest.fixture
def experience(store):
    return CompensationExperience(store)


class TestRecordObservation:
    @pytest.mark.asyncio
    async def test_persist_then_publish(self, store, experience):
        accepted, new_state = await experience.record_observation(
            "T_RED",
            CompensationDeviation(dx_m=-0.002, dy_m=0.001, yaw_deg=-0.8),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.001),
        )
        assert accepted is True
        assert experience.current is new_state
        yaw_state = new_state.estimator.combined("T_RED")
        assert (yaw_state.dx_m, yaw_state.dy_m) == (0.0, 0.0)
        assert yaw_state.yaw_deg == pytest.approx(-0.8)
        assert new_state.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.001)
        # 内存与硬盘是同一本账
        on_disk = store.load_state()
        assert on_disk.estimator.combined("T_RED") == new_state.estimator.combined("T_RED")
        assert on_disk.tool_push_estimator == new_state.tool_push_estimator
        assert on_disk.layer_fingerprints == FINGERPRINTS

    @pytest.mark.asyncio
    async def test_rejected_observation_returns_false_and_keeps_estimate(self, experience):
        accepted, _ = await experience.record_observation(
            "T_RED",
            CompensationDeviation(dx_m=0.05, dy_m=0.0, yaw_deg=-1.0),  # 超拒收半径
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(0.05, 0.0),
        )
        assert accepted is False
        # XY 拒收时整条观测不入账，不能留下半条 yaw 经验。
        assert experience.current.estimator.combined("T_RED") == CompensationDeviation()
        assert experience.current.tool_push_estimator.correction == ToolPushCorrection()

    @pytest.mark.asyncio
    async def test_old_snapshot_never_mutated(self, experience):
        await experience.record_observation(
            "T_RED",
            CompensationDeviation(),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        old_snapshot = experience.current
        await experience.record_observation(
            "T_RED",
            CompensationDeviation(),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        # 旧账原封不动：第二次入账只产生新快照，不涂改已发布快照
        assert old_snapshot.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)


class TestPersistFailure:
    @pytest.mark.asyncio
    async def test_observation_save_failure_keeps_old_snapshot(self, store, experience, monkeypatch):
        _accepted, good = await experience.record_observation(
            "T_RED",
            CompensationDeviation(),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )

        def boom(_state):
            raise OSError("disk full")

        monkeypatch.setattr(store, "save_state", boom)
        with pytest.raises(OSError):
            await experience.record_observation(
                "T_RED",
                CompensationDeviation(),
                yaw_measured=True,
                fingerprints=FINGERPRINTS,
                tool_push_increment=ToolPushCorrection(-0.001, 0.0),
            )
        # 旧快照继续生效，热路径读到的分毫不变；盘上也还是旧账
        assert experience.current is good
        assert experience.current.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)
        assert store.load_state().tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)

    @pytest.mark.asyncio
    async def test_activation_save_failure_keeps_old_flags(self, store, experience, monkeypatch):
        def boom(_state):
            raise OSError("read-only filesystem")

        monkeypatch.setattr(store, "save_state", boom)
        with pytest.raises(OSError):
            await experience.set_activation(yaw_active=False)
        assert experience.current.yaw_active is True


class TestWindows:
    @pytest.mark.asyncio
    async def test_set_activation_persists_flags(self, store, experience):
        new_state = await experience.set_activation(global_active=False, yaw_active=False)
        assert new_state.global_active is False
        assert new_state.yaw_active is False
        assert new_state.tray_active is True
        assert store.load_state().global_active is False

    @pytest.mark.asyncio
    async def test_reset_clears_estimator_keeps_flags_binds_fingerprints(self, experience):
        await experience.record_observation(
            "T_RED",
            CompensationDeviation(),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        await experience.set_activation(yaw_active=False)
        new_state = await experience.reset({"source": "new_fp"})
        assert new_state.layer_fingerprints == {"source": "new_fp"}
        assert new_state.estimator.combined("T_RED") == CompensationDeviation()
        assert new_state.tool_push_estimator.correction == ToolPushCorrection()
        # 操作工关掉的安全阀不被清空经验静默打开（issue #281）
        assert new_state.yaw_active is False
        assert new_state.board_anchor is None
        assert new_state.board_yaw_offset_deg == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_record_anchor_keeps_estimator(self, experience):
        await experience.record_observation(
            "T_RED",
            CompensationDeviation(),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        anchor = {"T_RED": SlotObservation(x_m=0.3, y_m=0.1, frame_angle_deg=12.0)}
        new_state = await experience.record_anchor(anchor)
        assert dict(new_state.board_anchor) == dict(anchor)
        assert new_state.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)

    @pytest.mark.asyncio
    async def test_apply_board_follow_keeps_tool_push_and_accumulates_yaw(self, experience):
        await experience.record_observation(
            "T_RED",
            CompensationDeviation(yaw_deg=-0.8),
            yaw_measured=True,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        anchor = {"T_RED": SlotObservation(x_m=0.3, y_m=0.1, frame_angle_deg=12.0)}
        transform = BoardTransform(dx_m=0.001, dy_m=0.0, rotation_deg=90.0, inlier_count=6, rms_residual_m=0.001)
        new_state = await experience.apply_board_follow(transform, anchor)
        assert new_state.board_yaw_offset_deg == pytest.approx(90.0)
        assert dict(new_state.board_anchor) == dict(anchor)
        combined = new_state.estimator.combined("T_RED")
        # yaw 天然板绑定不调整；工具向量由实际法兰 yaw 在应用时换系，存量不旋转。
        assert combined.yaw_deg == pytest.approx(-0.8)
        assert new_state.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)

    def test_reload_picks_up_external_change(self, store, experience):
        assert experience.current.global_active is True
        store.save_state(ExperienceState(FINGERPRINTS, False, True, True, True, CompensationEstimator()))
        reloaded = experience.reload()
        assert reloaded.global_active is False
        assert experience.current.global_active is False


class TestConcurrency:
    @pytest.mark.asyncio
    async def test_concurrent_commits_serialize_no_lost_update(self, store, experience):
        """场景 2 回归：学习入账与启停变更交错时两者都必须生效，不允许静默覆盖。"""
        await asyncio.gather(
            experience.record_observation(
                "T_RED",
                CompensationDeviation(),
                yaw_measured=True,
                fingerprints=FINGERPRINTS,
                tool_push_increment=ToolPushCorrection(-0.002, 0.0),
            ),
            experience.set_activation(global_active=False),
        )
        current = experience.current
        assert current.global_active is False
        assert current.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)
        on_disk = store.load_state()
        assert on_disk.global_active is False
        assert on_disk.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)
