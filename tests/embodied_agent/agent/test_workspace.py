# SPDX-License-Identifier: Apache-2.0
"""任务二工作区 aggregate(issue #311):板跟随提交顺序的 failure injection。

验收口径(先红后绿):
- 补偿持久化失败 → 内存建图先验不发布(两边一致停在旧世界,无半同步);
- 持久化成功 → 先验更新发生在写盘之后(顺序可断言,不允许先改内存再写盘);
- 裁决中止路径(误识别现形)→ 不提交、先验不动、补偿不跟随。
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import get_args, get_type_hints

import pytest

from embodied_agent.agent.observation.assessment import SceneAssessmentContext
from embodied_agent.agent.observation.models import ObservationTransition, RelationState
from embodied_agent.agent.tasks.assembly.models import RecoveryOutcome
from embodied_agent.agent.workspace import (
    AssemblyWorkspace,
    BoardAbortReason,
    BoardFollowAction,
    BoardFollowTrigger,
    SlotState,
    StepFailureStage,
    StepRecoveryKind,
    WorkspaceObject,
)
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from embodied_agent.vision.models import TrayObject

# 复用 tests/agent 的共享 Mock 群和 testkit 数据(tests/agent 目录入 sys.path)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import FailingCompensation, RecordingCompensation  # noqa: E402
from testkit_data import (  # noqa: E402
    FRAME_ANGLE_DEG,
    TRAY_PRIORS,
    block_instance_snapshot,
    tray_baseline_submission,
)


def _priors_probe(workspace) -> tuple:
    """提交顺序探针（原本地 RecordingCompensation.priors_at_persist 收敛为共享
    fake 的 probe 回调，#1331 整线评审 Standards-P2-2）：写盘发生的这一刻，
    内存先验必须还是旧值。"""
    return workspace.prior_positions(WorkspaceObject.tray("黄"))


def _translation(dx: float) -> BoardTransform:
    return BoardTransform(dx_m=dx, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.001)


def _observed_at(*, dx: float = 0.0) -> dict[str, SlotObservation]:
    """全板观测:六槽位于 先验 + (dx, 0) 处(整板一致平移)。英文键(board_pose seam 口径)。"""
    return {
        WorkspaceObject.tray(color).constellation_key: SlotObservation(
            x_m=xy[0] + dx, y_m=xy[1], frame_angle_deg=FRAME_ANGLE_DEG
        )
        for color, xy in TRAY_PRIORS.items()
    }


def _workspace(compensation) -> AssemblyWorkspace:
    ws = AssemblyWorkspace(compensation)
    for color, xy in TRAY_PRIORS.items():
        ws.record_mapping(WorkspaceObject.tray(color), xy, frame_angle_deg=FRAME_ANGLE_DEG)
    if isinstance(compensation, RecordingCompensation):
        compensation.workspace = ws
    return ws


class TestCommitOrdering:
    """先写盘后发布:补偿持久化是提交点,内存先验只在写盘成功后才动。"""

    @pytest.mark.asyncio
    async def test_persist_failure_keeps_old_world(self):
        """写盘失败 → 先验不发布:六槽全部停在旧位置,无半同步状态。"""
        compensation = FailingCompensation()
        ws = _workspace(compensation)
        before = ws.prior_positions(WorkspaceObject.tray("黄"))

        ok = await ws.commit_board_follow(_translation(0.03), _observed_at(dx=0.03))

        assert ok is False
        assert compensation.attempts == 1  # 确实尝试过写盘
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == before
        for color in TRAY_PRIORS:
            assert ws.prior_positions(WorkspaceObject.tray(color)) == (TRAY_PRIORS[color],)
            assert ws.prior_frame_angle(WorkspaceObject.tray(color)) == FRAME_ANGLE_DEG

    @pytest.mark.asyncio
    async def test_persist_success_publishes_after_persist(self):
        """写盘成功 → 先验发布;写盘时刻先验必须还是旧值(顺序反了即半同步)。"""
        compensation = RecordingCompensation(probe=_priors_probe)
        ws = _workspace(compensation)

        ok = await ws.commit_board_follow(_translation(0.03), _observed_at(dx=0.03))

        assert ok is True
        assert len(compensation.follows) == 1
        # 顺序断言:写盘发生的瞬间,内存先验仍是旧世界
        assert compensation.probe_results == [(TRAY_PRIORS["黄"],)]
        # 写盘成功后,先验随 M 平移发布
        assert ws.prior_positions(WorkspaceObject.tray("黄"))[0][0] == pytest.approx(0.50, abs=1e-9)
        # 纯平移不改变框角
        assert ws.prior_frame_angle(WorkspaceObject.tray("黄")) == pytest.approx(FRAME_ANGLE_DEG)

    @pytest.mark.asyncio
    async def test_commit_rotates_frame_angle_with_fold(self):
        """旋转提交:先验框角按真实 Δθ 叠加后 mod 90 折叠(ADR 0011 口径不变)。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        rotation = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=4.0, inlier_count=6, rms_residual_m=0.001)

        ok = await ws.commit_board_follow(rotation, _observed_at())

        assert ok is True
        assert ws.prior_frame_angle(WorkspaceObject.tray("黄")) == pytest.approx(FRAME_ANGLE_DEG + 4.0)


class TestPlacementRecord:
    """放置结果记录（固连关系派生，issue #1333 grilling 4/7）：CONFIRMED 记配对与
    排除；复检 FAILED 记 ANOMALOUS 只占槽；配对查询回答「块放哪了」。"""

    def _place(self, ws: AssemblyWorkspace, *, slot_xy=(0.47, 0.40), confirmed=True) -> None:
        """单次放置的最小装配：建托盘基线 → 登记实例色 → 建关系（FAILED 追加异常标记）。"""
        submission, profile = tray_baseline_submission({"T_YELLOW": slot_xy})
        ws.record_tray_baseline(submission, profile=profile)
        ws.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_YELLOW", reason="placement_action")
        if not confirmed:
            ws.mark_relation_anomalous(instance_id="B_RED_1", reason="placement_check_failed")

    def test_confirmed_records_pairing_and_exclusion(self):
        ws = _workspace(RecordingCompensation())
        self._place(ws)

        assert ws.placement_of("红") == "黄"
        assert ws.is_tray_occupied("黄")
        assert ws.placed_exclusions() == ((0.47, 0.40),)

    def test_failed_confirmation_records_occupation_only(self):
        """复检 FAILED：占用保护保留（ANOMALOUS 仍占槽），但不进排除集(位置未知,写入即毒化)。"""
        ws = _workspace(RecordingCompensation())
        self._place(ws, confirmed=False)

        assert ws.placement_of("红") == "黄"
        assert ws.is_tray_occupied("黄")
        assert ws.placed_exclusions() == ()

    def test_unplaced_block_has_no_pairing(self):
        ws = _workspace(RecordingCompensation())
        assert ws.placement_of("红") is None
        assert not ws.is_tray_occupied("黄")

    def test_reset_game_clears_everything(self):
        ws = _workspace(RecordingCompensation())
        self._place(ws)
        ws.reset_game()

        assert ws.placement_of("红") is None
        assert ws.placed_exclusions() == ()
        assert ws.mapped_count() == 0
        assert ws.current_exploration() is None
        assert ws.tray_slot_state("T_YELLOW") is SlotState.UNKNOWN


def _workspace_with_baseline() -> AssemblyWorkspace:
    """带六槽基线的工作区（TestBlockOnSlotRelation/TestTraySlotState 共用装配）。"""
    ws = _workspace(RecordingCompensation())
    submission, profile = tray_baseline_submission(
        {WorkspaceObject.tray(color).constellation_key: xy for color, xy in TRAY_PRIORS.items()}
    )
    ws.record_tray_baseline(submission, profile=profile)
    return ws


class TestBlockOnSlotRelation:
    """固连关系生命周期（issue #1333 grilling 4/7 决议 4/5/6 六契约）。"""

    def test_record_block_on_slot_establishes_confirmed(self):
        ws = _workspace_with_baseline()

        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")

        relation = ws.relation_for_block("B_RED_1")
        assert relation is not None
        assert relation.state is RelationState.CONFIRMED
        assert relation.established_by == "placement_action"
        assert relation.established_at  # UTC ISO 时间戳
        assert ws.relations_for_slot("T_GREEN") == (relation,)

    def test_mark_anomalous_appends_evidence_and_keeps_slot(self):
        """CONFIRMED→ANOMALOUS：证据追加，仍占槽（防重复放置）。"""
        ws = _workspace_with_baseline()
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")

        ws.mark_relation_anomalous(instance_id="B_RED_1", reason="block_deviation")

        relation = ws.relation_for_block("B_RED_1")
        assert relation.state is RelationState.ANOMALOUS
        assert "block_deviation" in relation.evidence_ids
        assert ws.is_tray_occupied("绿")
        assert ws.tray_slot_state("T_GREEN") is SlotState.OCCUPIED

    def test_mark_anomalous_without_relation_raises(self):
        ws = _workspace_with_baseline()
        with pytest.raises(KeyError):
            ws.mark_relation_anomalous(instance_id="B_GHOST", reason="none")

    def test_relation_cover_replaces_previous(self):
        """覆盖语义：同实例重放新槽 = 整条替换（frozen 值对象演进）。"""
        ws = _workspace_with_baseline()
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")

        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_BLUE", reason="placement_action")

        assert ws.relation_for_block("B_RED_1").slot_id == "T_BLUE"
        assert ws.relations_for_slot("T_GREEN") == ()


class TestTraySlotState:
    """槽位三态纯派生（issue #1333 grilling 4/7 决议 1）：不存第二份。"""

    def test_unknown_before_baseline(self):
        ws = _workspace(RecordingCompensation())
        assert ws.tray_slot_state("T_YELLOW") is SlotState.UNKNOWN

    def test_empty_after_baseline_without_relation(self):
        ws = _workspace_with_baseline()
        assert ws.tray_slot_state("T_GREEN") is SlotState.EMPTY

    def test_occupied_with_confirmed_or_anomalous_relation(self):
        ws = _workspace_with_baseline()
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")
        assert ws.tray_slot_state("T_GREEN") is SlotState.OCCUPIED

        ws.mark_relation_anomalous(instance_id="B_RED_1", reason="block_deviation")
        # 固连未撤销不降级：ANOMALOUS 仍 OCCUPIED
        assert ws.tray_slot_state("T_GREEN") is SlotState.OCCUPIED


class TestBaselineAndExploration:
    """托盘基线与探索快照（issue #1333 → #1339 W2 校验化提交）：基线即建图先验、
    实例色登记、快照发布查询；完整六槽 + 校验通过才提交，失败无半更新。"""

    def test_record_tray_baseline_writes_mapping_priors(self):
        """完整六槽提交成功：六槽基线/建图先验/框角建档全量写入（档案自洽）。"""
        ws = AssemblyWorkspace(RecordingCompensation())
        submission, profile = tray_baseline_submission({"T_RED": (0.30, 0.40)})
        ws.record_tray_baseline(submission, profile=profile)

        assert ws.mapped_count() == 6
        assert ws.prior_positions(WorkspaceObject.tray("红")) == ((0.30, 0.40),)
        assert ws.prior_frame_angle(WorkspaceObject.tray("红")) == pytest.approx(FRAME_ANGLE_DEG)
        assert ws.tray_slot_state("T_RED") is SlotState.EMPTY

    def test_record_tray_baseline_rejects_missing_slot(self):
        """缺槽（5/6）显式 ValueError，无半更新（基线未建、建图先验不写）。"""
        ws = AssemblyWorkspace(RecordingCompensation())
        submission, profile = tray_baseline_submission()
        slots = tuple(slot for slot in submission.slots if slot.slot_id != "T_RED")
        partial = replace(submission, slots=slots)

        with pytest.raises(ValueError, match="恰六槽"):
            ws.record_tray_baseline(partial, profile=profile)

        assert ws.tray_slot_state("T_RED") is SlotState.UNKNOWN
        assert ws.mapped_count() == 0

    def test_record_tray_baseline_rejects_wrong_color_set(self):
        """色集合错（T_CYAN 顶替槽色，纯块色永不匹配六槽基线）显式 ValueError。"""
        ws = AssemblyWorkspace(RecordingCompensation())
        submission, profile = tray_baseline_submission()
        slots = tuple(
            replace(slot, slot_id="T_CYAN", color="CYAN") if slot.slot_id == "T_RED" else slot
            for slot in submission.slots
        )

        with pytest.raises(ValueError, match="六色槽键"):
            ws.record_tray_baseline(replace(submission, slots=slots), profile=profile)

        assert ws.tray_slot_state("T_RED") is SlotState.UNKNOWN
        assert ws.mapped_count() == 0

    def test_record_tray_baseline_rejects_revision_mismatch(self):
        """提交包 revision 与当前档案不一致显式 ValueError（版本不匹配）。"""
        ws = AssemblyWorkspace(RecordingCompensation())
        submission, profile = tray_baseline_submission(revision=1)
        newer_profile = tray_baseline_submission(revision=2)[1]

        with pytest.raises(ValueError, match="不一致"):
            ws.record_tray_baseline(submission, profile=newer_profile)

        assert ws.tray_slot_state("T_RED") is SlotState.UNKNOWN
        assert ws.mapped_count() == 0

    def test_record_tray_baseline_rejects_profile_mismatch(self):
        """构型矛盾（半数槽整体移位 50mm，非同一刚体）显式 ValueError，无半更新。"""
        ws = AssemblyWorkspace(RecordingCompensation())
        submission, profile = tray_baseline_submission()
        moved = tuple(
            replace(slot, center_xy_m=(slot.center_xy_m[0] + 0.05, slot.center_xy_m[1]))
            if slot.slot_id in ("T_RED", "T_ORANGE", "T_YELLOW")
            else slot
            for slot in submission.slots
        )

        with pytest.raises(ValueError, match="构型不一致"):
            ws.record_tray_baseline(replace(submission, slots=moved), profile=profile)

        assert ws.tray_slot_state("T_RED") is SlotState.UNKNOWN
        assert ws.mapped_count() == 0

    def test_publish_and_query_exploration(self):
        ws = _workspace(RecordingCompensation())
        assert ws.current_exploration() is None

        snapshot = block_instance_snapshot({"B_RED_1": "RED"})
        ws.publish_exploration(snapshot)

        assert ws.current_exploration() is snapshot

    def test_publish_registers_instance_colors_for_chinese_queries(self):
        ws = _workspace(RecordingCompensation())
        submission, profile = tray_baseline_submission({"T_YELLOW": (0.47, 0.40)})
        ws.record_tray_baseline(submission, profile=profile)
        ws.publish_exploration(block_instance_snapshot({"B_CYAN_1": "CYAN"}))
        ws.record_block_on_slot(instance_id="B_CYAN_1", slot_id="T_YELLOW", reason="placement_action")

        assert ws.placement_of("青") == "黄"
        assert ws.placed_blocks() == (("青", "黄"),)

    def test_register_instance_color_derives_placement_queries(self):
        """装配步先行登记实例色（多目测量后、固连建立前后）：placement_of/placed_blocks 正确返回。"""
        ws = _workspace(RecordingCompensation())
        submission, profile = tray_baseline_submission({"T_YELLOW": (0.47, 0.40)})
        ws.record_tray_baseline(submission, profile=profile)
        ws.register_instance_color("B_CYAN_1", "青")  # 中文色入参归一为英文
        ws.record_block_on_slot(instance_id="B_CYAN_1", slot_id="T_YELLOW", reason="placement_action")

        assert ws.placement_of("青") == "黄"
        assert ws.placed_blocks() == (("青", "黄"),)

    def test_instance_color_query(self):
        """实例色公开查询：登记（中文入参归一英文）→ 返回英文色；未登记 → None。"""
        ws = _workspace(RecordingCompensation())
        ws.register_instance_color("B_CYAN_1", "青")

        assert ws.instance_color("B_CYAN_1") == "CYAN"
        assert ws.instance_color("B_UNREGISTERED_1") is None


class TestSlideoutExclusion:
    """复检「滑出」档排除圆心（世界固定点，不随板跟随传播）。"""

    def _workspace_with_slideout(self) -> AssemblyWorkspace:
        ws = _workspace(RecordingCompensation())
        submission, profile = tray_baseline_submission({"T_GREEN": TRAY_PRIORS["绿"]})
        ws.record_tray_baseline(submission, profile=profile)
        ws.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")
        ws.record_slideout_exclusion((0.30, 0.42), reason="slideout_detected")
        return ws

    def test_slideout_exclusion_merged_into_placed_exclusions(self):
        ws = self._workspace_with_slideout()
        assert ws.placed_exclusions() == (TRAY_PRIORS["绿"], (0.30, 0.42))

    def test_reset_game_clears_slideout_exclusion(self):
        ws = self._workspace_with_slideout()
        ws.reset_game()
        assert ws.placed_exclusions() == ()

    @pytest.mark.asyncio
    async def test_slideout_exclusion_not_propagated_by_board_follow(self):
        """板跟随只传播基线派生圆心；滑出圆心是世界固定点，坐标不变。"""
        ws = self._workspace_with_slideout()

        ok = await ws.commit_board_follow(_translation(0.03), _observed_at(dx=0.03))

        assert ok is True
        green_x, green_y = TRAY_PRIORS["绿"]
        assert ws.placed_exclusions() == ((green_x + 0.03, green_y), (0.30, 0.42))


class TestFollowTrigger:
    """三信号触发判定（tray_angle=None 跳过框角跳变）。"""

    def test_none_angle_skips_jump_check(self):
        """无角度证据（None）：位置/歧义两信号照常，框角跳变判定跳过。"""
        ws = _workspace(RecordingCompensation())

        assert ws.follow_trigger("黄", TRAY_PRIORS["黄"], None, available_count=1) is None
        assert (
            ws.follow_trigger("黄", (TRAY_PRIORS["黄"][0] + 0.05, TRAY_PRIORS["黄"][1]), None, available_count=1)
            is BoardFollowTrigger.POSITION_DEVIATION
        )
        assert ws.follow_trigger("黄", TRAY_PRIORS["黄"], None, available_count=2) is BoardFollowTrigger.AMBIGUITY

    def test_angle_jump_still_detected_when_angle_provided(self):
        """有角度证据：框角跳变照常触发（改动不降低既有信号敏感度）。"""
        ws = _workspace(RecordingCompensation())
        assert (
            ws.follow_trigger("黄", TRAY_PRIORS["黄"], FRAME_ANGLE_DEG + 5.0, available_count=1)
            is BoardFollowTrigger.FRAME_ANGLE_JUMP
        )


class TestBoardFollowPropagatesBaseline:
    """板跟随传播基线（issue #1333 grilling 4/7 决议 6 契约：板动即排除圆心跟随）。"""

    @pytest.mark.asyncio
    async def test_exclusion_follows_board_via_baseline(self):
        """CONFIRMED 关系的排除圆心 = 基线槽坐标：板平移后基线随 M 传播，
        排除圆心指向新位置（原 _placed_positions 传播语义）。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        submission, profile = tray_baseline_submission({"T_GREEN": TRAY_PRIORS["绿"]})
        ws.record_tray_baseline(submission, profile=profile)
        ws.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")

        ok = await ws.commit_board_follow(_translation(0.03), _observed_at(dx=0.03))

        assert ok is True
        green_x, green_y = TRAY_PRIORS["绿"]
        assert ws.placed_exclusions() == ((green_x + 0.03, green_y),)


class TestAbortNeverCommits:
    """裁决中止路径行为不变:误识别现形 → 不提交、先验不动、补偿不跟随。"""

    @pytest.mark.asyncio
    async def test_misidentification_aborts_without_commit(self):
        """选中候选不在板几何上(残留块 89mm 实锤场景)→ ABORT,零副作用。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        residual = TrayObject(x=0.47 + 0.089, y=0.40, color="黄")  # 残留在邻槽的块被当成黄托盘

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[residual],
            observed=_observed_at(),  # 全板观测:板未动
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.ABORT
        assert outcome.reason is BoardAbortReason.MISIDENTIFICATION
        assert compensation.follows == []
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == (TRAY_PRIORS["黄"],)

    @pytest.mark.asyncio
    async def test_unreconstructable_aborts_without_commit(self):
        """特征不足(只检到 2 槽)→ 诚实声明不可重建 → ABORT,零副作用。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        partial = {key: slot for key, slot in _observed_at(dx=0.03).items() if key in ("T_RED", "T_ORANGE")}

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[TrayObject(x=0.50, y=0.40, color="黄")],
            observed=partial,
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.ABORT
        assert outcome.reason is BoardAbortReason.UNRECONSTRUCTABLE
        assert compensation.follows == []


class TestObservationContext:
    """observation_context：一次性导出不可变评估上下文（issue #1331 W3，评估函数
    不接收可变 workspace 对象）。"""

    def test_exports_baseline_relations_and_instance_colors(self):
        ws = _workspace_with_baseline()
        ws.register_instance_color("INST_RED_1", "RED")
        ws.record_block_on_slot(instance_id="INST_RED_1", slot_id="T_RED", reason="placement_action")

        ctx = ws.observation_context()

        assert isinstance(ctx, SceneAssessmentContext)
        baseline = dict(ctx.tray_baseline)
        assert set(baseline) == {WorkspaceObject.tray(color).constellation_key for color in TRAY_PRIORS}
        assert all(isinstance(slot, SlotObservation) for slot in baseline.values())
        assert any(rel.instance_id == "INST_RED_1" and rel.state is RelationState.CONFIRMED for rel in ctx.relations)
        assert dict(ctx.instance_colors)["INST_RED_1"] == "RED"

    def test_exports_anomalous_relations_untouched(self):
        """ANOMALOUS 关系也照实导出（评估层按状态裁决：ANOMALOUS 不入板锚点）。"""
        ws = _workspace_with_baseline()
        ws.register_instance_color("INST_CYAN_1", "CYAN")
        ws.record_block_on_slot(instance_id="INST_CYAN_1", slot_id="T_GREEN", reason="placement_action")
        ws.mark_relation_anomalous(instance_id="INST_CYAN_1", reason="偏离")

        ctx = ws.observation_context()

        anomalous = [rel for rel in ctx.relations if rel.state is RelationState.ANOMALOUS]
        assert len(anomalous) == 1
        assert anomalous[0].instance_id == "INST_CYAN_1"
        assert dict(ctx.instance_colors)["INST_CYAN_1"] == "CYAN"

    def test_snapshot_reflects_latest_state_per_call(self):
        """一次性导出=快照语义：每次调用反映调用时刻的最新状态，不影响后续写入。"""
        ws = _workspace_with_baseline()

        before = ws.observation_context()
        assert before.relations == ()

        ws.register_instance_color("INST_RED_1", "RED")
        ws.record_block_on_slot(instance_id="INST_RED_1", slot_id="T_RED", reason="placement_action")
        after = ws.observation_context()

        assert before.relations == ()  # 前一次导出的不可变快照不受后续写入影响
        assert len(after.relations) == 1


def _transition(kind: str, *, instance_id: str | None = None) -> ObservationTransition:
    """观察事件构造（帧级原子提交测试入参）。"""
    return ObservationTransition(
        kind=kind,  # type: ignore[arg-type]
        scope="tray" if kind == "board_moved" else "block",
        instance_id=instance_id,
        previous_xy_m=(0.10, 0.20),
        current_xy_m=(0.16, 0.20),
        board_transform=_translation(0.03) if kind == "board_moved" else None,
        evidence_ids=(),
        reason=f"test:{kind}",
    )


class TestObservationTransitionCommit:
    """帧级原子提交入口（issue #1331 §八/#1357，L1）：只经
    apply_observation_transitions 批量提交断言状态，断言只走公开查询。"""

    def _atomic_workspace(self, compensation) -> AssemblyWorkspace:
        """六槽/单槽基线 + 一条 CONFIRMED 固连关系（原子提交被测装配）。"""
        ws = AssemblyWorkspace(compensation)
        submission, profile = tray_baseline_submission({"T_GREEN": TRAY_PRIORS["绿"]})
        ws.record_tray_baseline(submission, profile=profile)
        ws.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ws.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")
        if isinstance(compensation, RecordingCompensation):
            compensation.workspace = ws
        return ws

    @pytest.mark.asyncio
    async def test_board_moved_commits_baseline_via_atomic_entry(self):
        """board_moved 经原子入口复用 commit_board_follow：基线随 M 传播（排除
        圆心指向新位置），board_revision 递增。"""
        compensation = RecordingCompensation()
        ws = self._atomic_workspace(compensation)

        result = await ws.apply_observation_transitions([_transition("board_moved")])

        assert result.applied is True
        assert result.board_revision == 1
        assert len(compensation.follows) == 1
        green_x, green_y = TRAY_PRIORS["绿"]
        assert ws.placed_exclusions() == ((green_x + 0.03, green_y),)

    @pytest.mark.asyncio
    async def test_illegal_event_rejected_without_changes(self):
        """非法事件：applied=False，不做任何内存变化（板不提交、关系不动）。"""
        compensation = RecordingCompensation()
        ws = self._atomic_workspace(compensation)

        result = await ws.apply_observation_transitions([_transition("bogus")])

        assert result.applied is False
        assert "非法观察事件" in result.reason
        assert compensation.follows == []
        assert ws.relation_for_block("B_RED_1").state is RelationState.CONFIRMED

    @pytest.mark.asyncio
    async def test_board_persist_failure_no_half_update(self):
        """板持久化失败：applied=False，基线不动、moved 块关系也不被标异常
        （原子提交无半更新）。"""
        compensation = FailingCompensation()
        ws = self._atomic_workspace(compensation)
        before = ws.prior_positions(WorkspaceObject.tray("绿"))

        result = await ws.apply_observation_transitions(
            [_transition("board_moved"), _transition("moved", instance_id="B_RED_1")]
        )

        assert result.applied is False
        assert ws.prior_positions(WorkspaceObject.tray("绿")) == before
        assert ws.relation_for_block("B_RED_1").state is RelationState.CONFIRMED

    @pytest.mark.asyncio
    async def test_occluded_keeps_confirmed_relation(self):
        """occluded 不撤销固连：applied=True，关系仍 CONFIRMED，板版本号不动。"""
        compensation = RecordingCompensation()
        ws = self._atomic_workspace(compensation)

        result = await ws.apply_observation_transitions([_transition("occluded", instance_id="B_RED_1")])

        assert result.applied is True
        assert ws.relation_for_block("B_RED_1").state is RelationState.CONFIRMED
        assert result.board_revision == 0
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_board_inconsistent_keeps_old_baseline(self):
        """board_inconsistent 事件不修改旧基线（#1380 三态：INCONSISTENT 保留旧
        状态，既不传播也不回滚——禁止按旧坐标执行动作由消费方 W6 复核闸承接）。"""
        compensation = RecordingCompensation()
        ws = self._atomic_workspace(compensation)
        before = ws.prior_positions(WorkspaceObject.tray("绿"))

        result = await ws.apply_observation_transitions(
            [
                ObservationTransition(
                    kind="board_inconsistent",
                    scope="scene",
                    instance_id=None,
                    previous_xy_m=None,
                    current_xy_m=None,
                    board_transform=None,
                    evidence_ids=(),
                    reason="锚点无法由一个刚体模型解释",
                )
            ]
        )

        assert result.applied is True
        assert result.board_revision == 0
        assert ws.prior_positions(WorkspaceObject.tray("绿")) == before
        assert ws.relation_for_block("B_RED_1").state is RelationState.CONFIRMED
        assert compensation.follows == []


class TestFollowSignificanceVerdict:
    """跟随显著性判定走 board_motion_verdict（#1380：与位移幅值解耦，无固定
    25mm/3° 门槛）——亚噪声位移仅裁决不写补偿，显著位移写补偿传播。"""

    @pytest.mark.asyncio
    async def test_sub_noise_motion_resolves_without_commit(self):
        """亚噪声位移（2mm < 3σ_floor=3mm，精拟合）：FOLLOW 但不写补偿、先验不动。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        before = ws.prior_positions(WorkspaceObject.tray("黄"))
        residual = TrayObject(x=TRAY_PRIORS["黄"][0] + 0.002, y=TRAY_PRIORS["黄"][1], color="黄")

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[residual],
            observed=_observed_at(dx=0.002),
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.FOLLOW
        assert compensation.follows == []
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == before

    @pytest.mark.asyncio
    async def test_weak_evidence_small_motion_not_significant(self):
        """弱证据（3 锚点带 ±7mm 残差 → σ≈4mm 量级）下 5mm 均值位移不显著——
        幅值相同、拟合不确定度不同，判定随证据伸缩（旧固定 25mm 门槛则两例同判）。
        锚点取非共线三槽（红/橙/绿），x 向偏移 +12/−2/+5mm（均值 +5mm）。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        offsets = {"T_RED": 0.012, "T_ORANGE": -0.002, "T_GREEN": 0.005}
        observed = {
            key: replace(slot, x_m=slot.x_m + offsets[key]) for key, slot in _observed_at().items() if key in offsets
        }
        residual = TrayObject(x=TRAY_PRIORS["黄"][0] + 0.005, y=TRAY_PRIORS["黄"][1], color="黄")

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[residual],
            observed=observed,
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.FOLLOW
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_significant_motion_commits(self):
        """显著位移（30mm ≫ 3σ）：写补偿、先验随 M 传播（board_revision +1）。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[TrayObject(x=TRAY_PRIORS["黄"][0] + 0.03, y=TRAY_PRIORS["黄"][1], color="黄")],
            observed=_observed_at(dx=0.03),
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.FOLLOW
        assert len(compensation.follows) == 1
        assert ws.prior_positions(WorkspaceObject.tray("黄"))[0][0] == pytest.approx(
            TRAY_PRIORS["黄"][0] + 0.03, abs=1e-9
        )


class TestStepFailureAndRecovery:
    """单步失败统计与恢复状态（#1400）：workspace 聚合为单一事实源，step/task
    只上报不自存；恢复释放不建立任何放置关系。"""

    def _workspace(self) -> AssemblyWorkspace:
        return AssemblyWorkspace(FailingCompensation())

    def test_update_step_failure_accumulates_shared_count(self):
        """全阶段共享单一计数：跨阶段累计（记录条数 = 失败次数）、失败阶段按发生
        顺序保留，各步计数互相独立。"""
        ws = self._workspace()

        ws.update_step_failure(
            step_seq=3, stage=StepFailureStage.LOCATE_SOURCE, reason="block_not_found", evidence_ids=("ev-a",)
        )
        ws.update_step_failure(step_seq=3, stage=StepFailureStage.CARRY_CONFIRM, reason="carried_unconfirmed")

        stats = ws.step_stats(3)
        assert stats.count == 2
        assert stats.stages == ("locate_source", "carry_confirm")
        assert [failure.reason for failure in stats.failures] == ["block_not_found", "carried_unconfirmed"]
        assert stats.failures[0].evidence_ids == ("ev-a",)
        assert stats.failures[0].recorded_at  # UTC ISO 时间戳已填充
        assert stats.recovery is None
        # 各步独立：未记录步骤为空统计
        assert ws.step_stats(4).count == 0
        assert ws.step_failure_count(3) == 2
        assert ws.step_failure_count(4) == 0

    def test_update_step_failure_rejects_invalid_stage(self):
        """非法失败阶段在记录时校验拒绝（先验证后提交，与帧级原子纪律同口径）。"""
        ws = self._workspace()

        with pytest.raises(ValueError):
            ws.update_step_failure(step_seq=1, stage="bogus_stage")  # type: ignore[arg-type]
        assert ws.step_stats(1).count == 0  # 失败不半更新

    def test_recovery_release_records_state_without_relations(self):
        """恢复释放（RECOVERY_RELEASED 语义）只记录恢复状态：不建立
        BlockOnSlotRelation/BlockOnBlockRelation（#1400 决议 5/#1399 §八.7）。"""
        ws = self._workspace()

        ws.record_recovery_release(
            step_seq=1,
            kind=StepRecoveryKind.RECOVERY_RELEASED,
            instance_id="instance-x",
            xy_m=(0.3, -0.3),
            z_m=0.04,
            cause=None,
            evidence_ids=("recovery-ev",),
            snapshot_revision=7,
        )

        stats = ws.step_stats(1)
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.RECOVERY_RELEASED
        assert stats.recovery.instance_id == "instance-x"
        assert stats.recovery.xy_m == (0.3, -0.3)
        assert stats.recovery.snapshot_revision == 7
        # 零放置关系：槽固连与叠放关系均为 None，且与恢复状态查询互不干扰
        assert ws.relation_for_block("instance-x") is None
        assert ws.block_on_block_relation("instance-x") is None

    def test_recovery_release_records_returned_to_origin_with_none_cause(self):
        """原位放回（returned_to_origin，cause 为 None）同样只记录状态、不建关系；
        恢复记录与关系记录互相独立（后续正常放置仍可建立关系）。"""
        ws = self._workspace()

        ws.record_recovery_release(
            step_seq=2,
            kind=StepRecoveryKind.RETURNED_TO_ORIGIN,
            instance_id="instance-y",
            xy_m=(0.1, -0.2),
            z_m=0.04,
            evidence_ids=(),
        )
        ws.record_block_on_slot(instance_id="instance-y", slot_id="T_RED", reason="placement_action")

        stats = ws.step_stats(2)
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.RETURNED_TO_ORIGIN
        assert stats.recovery.cause is None
        # 恢复状态与放置关系为两套独立聚合：后续正常放置仍建立固连关系
        assert ws.relation_for_block("instance-y").established_by == "placement_action"

    def test_recovery_kind_vocabularies_locked_1to1(self):
        """恢复结果词汇表 1:1 映射锁定（#1400 双词表：#1399 ``RecoveryOutcome.kind``
        Literal 与 workspace ``StepRecoveryKind`` 为分层双份定义，转换点
        ``StepRecoveryKind(outcome.kind)`` 唯一）。任一侧增/删字面量而未同步另一侧
        （转换即 ValueError、恢复状态静默丢失）本测试即红。"""
        literals = get_args(get_type_hints(RecoveryOutcome)["kind"])
        assert len(literals) == len(StepRecoveryKind)  # 一对一
        for literal in literals:
            assert StepRecoveryKind(literal).value == literal  # 每一侧字面量在另一侧可构造
        # 反向：workspace 侧全部值都出现在 #1399 恢复结果合法字面量集合中
        assert {member.value for member in StepRecoveryKind} == set(literals)

    def test_recovery_release_rejects_invalid_kind(self):
        """非法恢复结果种类在记录时校验拒绝（无半更新）。"""
        ws = self._workspace()

        with pytest.raises(ValueError):
            ws.record_recovery_release(step_seq=1, kind="bogus_kind")  # type: ignore[arg-type]
        assert ws.step_stats(1).recovery is None

    def test_recovery_release_overwrites_latest_and_reset_clears(self):
        """同一步反复记录 = 覆盖替换（最后一条为准）；reset_game 清空失败统计与
        恢复状态（新一局从零计数）。"""
        ws = self._workspace()
        ws.update_step_failure(step_seq=1, stage=StepFailureStage.PICK, reason="pick_action_failed")
        ws.record_recovery_release(step_seq=1, kind=StepRecoveryKind.NOT_RECOVERED, failure_code="release_failed")
        ws.record_recovery_release(step_seq=1, kind=StepRecoveryKind.NOT_RECOVERED, failure_code="no_safe_release_spot")

        assert ws.step_stats(1).recovery.failure_code == "no_safe_release_spot"  # 覆盖替换，最后一条为准
        ws.reset_game()
        assert ws.step_stats(1).count == 0
        assert ws.step_stats(1).recovery is None
