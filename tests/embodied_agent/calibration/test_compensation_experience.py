# SPDX-License-Identifier: Apache-2.0
"""补偿经验状态管家（issue #308）：prepare → persist → publish 铁律的 interface 测试。

铁律：任何领域变更先构造新快照、原子持久化成功后才一次性发布；持久化失败时
旧快照继续生效——内存真相与落盘真相任何时刻都是同一本账。
v6（issue #331，ADR 0013）：yaw 入账不再按托盘拆分，单层共享估计器。
"""

from __future__ import annotations

import asyncio

import pytest

from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from embodied_agent.calibration.compensation.core import SharedYawEstimator
from embodied_agent.calibration.compensation.experience import CompensationExperience
from embodied_agent.calibration.compensation.store import ExperienceState, PlacementCompensationStore
from robot_protocol.compensation_math import ToolPushCorrection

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
            yaw_sample_deg=-0.8,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.001),
        )
        assert accepted is True
        assert experience.current is new_state
        assert new_state.estimator.yaw_deg == pytest.approx(-0.8)
        assert new_state.estimator.sample_count == 1
        assert new_state.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.001)
        # 内存与硬盘是同一本账
        on_disk = store.load_state()
        assert on_disk.estimator == new_state.estimator
        assert on_disk.tool_push_estimator == new_state.tool_push_estimator
        assert on_disk.layer_fingerprints == FINGERPRINTS

    @pytest.mark.asyncio
    async def test_rejected_observation_returns_false_and_keeps_estimate(self, experience):
        accepted, _ = await experience.record_observation(
            yaw_sample_deg=-1.0,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(0.05, 0.0),  # 超拒收半径
        )
        assert accepted is False
        # 推压拒收时整条观测不入账，不能留下半条 yaw 经验。
        assert experience.current.estimator == SharedYawEstimator()
        assert experience.current.tool_push_estimator.correction == ToolPushCorrection()

    @pytest.mark.asyncio
    async def test_yaw_guard_skip_keeps_existing_yaw(self, experience):
        """yaw_sample_deg=None（框角守卫拒学/yaw 超上限）：yaw 通道保持既有估计，推压照学。"""
        await experience.record_observation(
            yaw_sample_deg=-0.8,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        accepted, new_state = await experience.record_observation(
            yaw_sample_deg=None,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(0.001, 0.0),
        )
        assert accepted is True
        assert new_state.estimator.yaw_deg == pytest.approx(-0.8)
        assert new_state.estimator.sample_count == 1
        assert new_state.tool_push_estimator.sample_count == 2

    @pytest.mark.asyncio
    async def test_old_snapshot_never_mutated(self, experience):
        await experience.record_observation(
            yaw_sample_deg=None,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        old_snapshot = experience.current
        await experience.record_observation(
            yaw_sample_deg=None,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        # 旧账原封不动：第二次入账只产生新快照，不涂改已发布快照
        assert old_snapshot.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)


class TestUnboundPurge:
    """指纹失效=作废（issue #659）：旧估计/锚点/板 yaw 偏移不得随首笔入账重绑复活。

    现场实锤（2026-08-21）：重标定后首笔入账把旧板偏移 +69.97° 与旧学习 +2.36°
    原样重绑到新指纹，幻影修正 −17.67° 施加到整轮放置。
    """

    @pytest.mark.asyncio
    async def test_first_ingest_on_stale_state_purges_before_binding(self, store, experience):
        stale_fp = {"source": "fp_old"}
        new_fp = {"source": "fp_new"}
        # 构造失效态：旧指纹 + 旧学习 yaw + 旧推压 + 旧板偏移 + 旧锚点
        await experience.record_observation(
            yaw_sample_deg=-2.36,
            fingerprints=stale_fp,
            tool_push_increment=ToolPushCorrection(-0.002, 0.001),
        )
        anchor = {"T_RED": SlotObservation(x_m=0.3, y_m=0.1, frame_angle_deg=12.0)}
        transform = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=69.97, inlier_count=6, rms_residual_m=0.001)
        await experience.apply_board_follow(transform, anchor)
        assert experience.current.board_yaw_offset_deg == pytest.approx(69.97)
        # 重标定后首笔入账：指纹变了 → 旧世界作废清零再绑定，首样本全量建基准
        accepted, new_state = await experience.record_observation(
            yaw_sample_deg=-0.5,
            fingerprints=new_fp,
            tool_push_increment=ToolPushCorrection(-0.001, 0.0),
        )
        assert accepted is True
        assert new_state.layer_fingerprints == new_fp
        assert new_state.board_yaw_offset_deg == pytest.approx(0.0)
        assert new_state.board_anchor is None
        assert new_state.estimator.yaw_deg == pytest.approx(-0.5)
        assert new_state.estimator.sample_count == 1
        assert new_state.tool_push_estimator.correction == ToolPushCorrection(-0.001, 0.0)

    @pytest.mark.asyncio
    async def test_stale_purge_keeps_activation_flags(self, store, experience):
        """作废清零与显式 reset 同语义：操作工关掉的通道安全阀不被静默打开（issue #281）。"""
        await experience.record_observation(
            yaw_sample_deg=None,
            fingerprints={"source": "fp_old"},
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        await experience.set_activation(yaw_active=False)
        _, new_state = await experience.record_observation(
            yaw_sample_deg=-0.5,
            fingerprints={"source": "fp_new"},
            tool_push_increment=ToolPushCorrection(-0.001, 0.0),
        )
        assert new_state.yaw_active is False

    @pytest.mark.asyncio
    async def test_record_anchor_on_stale_state_purges_then_binds(self, store, experience):
        """建档窗口同样执行失效=作废：旧估计/锚点/板偏移清零，新锚点绑新指纹。"""
        await experience.record_observation(
            yaw_sample_deg=-2.36,
            fingerprints={"source": "fp_old"},
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        old_anchor = {"T_RED": SlotObservation(x_m=0.3, y_m=0.1, frame_angle_deg=12.0)}
        transform = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=69.97, inlier_count=6, rms_residual_m=0.001)
        await experience.apply_board_follow(transform, old_anchor)
        new_anchor = {"T_BLUE": SlotObservation(x_m=0.5, y_m=0.2, frame_angle_deg=-3.0)}
        new_state = await experience.record_anchor(new_anchor, fingerprints={"source": "fp_new"})
        assert new_state.layer_fingerprints == {"source": "fp_new"}
        assert dict(new_state.board_anchor) == dict(new_anchor)
        assert new_state.board_yaw_offset_deg == pytest.approx(0.0)
        assert new_state.estimator == SharedYawEstimator()
        assert new_state.tool_push_estimator.correction == ToolPushCorrection()

    @pytest.mark.asyncio
    async def test_record_anchor_without_fingerprints_keeps_old_semantics(self, experience):
        """fingerprints 缺省（缺标定层）：保持旧语义只建档，不动失效态内容。"""
        await experience.record_observation(
            yaw_sample_deg=-2.36,
            fingerprints={"source": "fp_old"},
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        new_anchor = {"T_BLUE": SlotObservation(x_m=0.5, y_m=0.2, frame_angle_deg=-3.0)}
        new_state = await experience.record_anchor(new_anchor)
        assert dict(new_state.board_anchor) == dict(new_anchor)
        assert new_state.layer_fingerprints == {"source": "fp_old"}
        assert new_state.estimator.yaw_deg == pytest.approx(-2.36)

    @pytest.mark.asyncio
    async def test_ingest_on_bound_state_keeps_estimates(self, experience):
        """已绑定态正常入账：不触发作废，板偏移与学习值照常累积。"""
        await experience.record_observation(
            yaw_sample_deg=-1.0,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        anchor = {"T_RED": SlotObservation(x_m=0.3, y_m=0.1, frame_angle_deg=12.0)}
        transform = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=30.0, inlier_count=6, rms_residual_m=0.001)
        await experience.apply_board_follow(transform, anchor)
        accepted, new_state = await experience.record_observation(
            yaw_sample_deg=-0.6,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(0.001, 0.0),
        )
        assert accepted is True
        assert new_state.board_yaw_offset_deg == pytest.approx(30.0)
        assert dict(new_state.board_anchor) == dict(anchor)
        assert new_state.estimator.sample_count == 2
        assert new_state.estimator.yaw_deg == pytest.approx(-1.3)


class TestPersistFailure:
    @pytest.mark.asyncio
    async def test_observation_save_failure_keeps_old_snapshot(self, store, experience, monkeypatch):
        _accepted, good = await experience.record_observation(
            yaw_sample_deg=None,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )

        def boom(_state):
            raise OSError("disk full")

        monkeypatch.setattr(store, "save_state", boom)
        with pytest.raises(OSError):
            await experience.record_observation(
                yaw_sample_deg=None,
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
        new_state = await experience.set_activation(xy_active=False, yaw_active=False)
        assert new_state.xy_active is False
        assert new_state.yaw_active is False
        assert store.load_state().xy_active is False

    @pytest.mark.asyncio
    async def test_reset_clears_estimator_keeps_flags_binds_fingerprints(self, experience):
        await experience.record_observation(
            yaw_sample_deg=-0.8,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        await experience.set_activation(yaw_active=False)
        new_state = await experience.reset({"source": "new_fp"})
        assert new_state.layer_fingerprints == {"source": "new_fp"}
        assert new_state.estimator == SharedYawEstimator()
        assert new_state.tool_push_estimator.correction == ToolPushCorrection()
        # 操作工关掉的安全阀不被清空经验静默打开（issue #281）
        assert new_state.yaw_active is False
        assert new_state.board_anchor is None
        assert new_state.board_yaw_offset_deg == pytest.approx(0.0)

    @pytest.mark.asyncio
    async def test_record_anchor_keeps_estimator(self, experience):
        await experience.record_observation(
            yaw_sample_deg=None,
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
            yaw_sample_deg=-0.8,
            fingerprints=FINGERPRINTS,
            tool_push_increment=ToolPushCorrection(-0.002, 0.0),
        )
        anchor = {"T_RED": SlotObservation(x_m=0.3, y_m=0.1, frame_angle_deg=12.0)}
        transform = BoardTransform(dx_m=0.001, dy_m=0.0, rotation_deg=90.0, inlier_count=6, rms_residual_m=0.001)
        new_state = await experience.apply_board_follow(transform, anchor)
        assert new_state.board_yaw_offset_deg == pytest.approx(90.0)
        assert dict(new_state.board_anchor) == dict(anchor)
        # 块-框相对角天然板绑定不调整；工具向量由实际法兰 yaw 在应用时换系，存量不旋转。
        assert new_state.estimator.yaw_deg == pytest.approx(-0.8)
        assert new_state.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)

    def test_reload_picks_up_external_change(self, store, experience):
        assert experience.current.xy_active is True
        store.save_state(ExperienceState(FINGERPRINTS, False, True, SharedYawEstimator()))
        reloaded = experience.reload()
        assert reloaded.xy_active is False
        assert experience.current.xy_active is False


class TestConcurrency:
    @pytest.mark.asyncio
    async def test_concurrent_commits_serialize_no_lost_update(self, store, experience):
        """场景 2 回归：学习入账与启停变更交错时两者都必须生效，不允许静默覆盖。"""
        await asyncio.gather(
            experience.record_observation(
                yaw_sample_deg=None,
                fingerprints=FINGERPRINTS,
                tool_push_increment=ToolPushCorrection(-0.002, 0.0),
            ),
            experience.set_activation(xy_active=False),
        )
        current = experience.current
        assert current.xy_active is False
        assert current.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)
        on_disk = store.load_state()
        assert on_disk.xy_active is False
        assert on_disk.tool_push_estimator.correction == ToolPushCorrection(-0.002, 0.0)
