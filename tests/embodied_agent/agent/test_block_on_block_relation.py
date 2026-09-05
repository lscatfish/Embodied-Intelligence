# SPDX-License-Identifier: Apache-2.0
"""叠放关系（BlockOnBlockRelation）与叠放执行（issue #1338 §六/C2 #1367）。

工作区叠放关系单测：独立表建立/查询/异常/清理，不污染既有槽固连单一事实源
（放置清单不重复派生）；叠放单步执行：承载确认闸（只接受已确认落槽）、目标侧
重新观测承载顶面、携带状态未确认保持抬升不释放按失败次数恢复、叠放复检四档、
建立 BlockOnBlockRelation 且不伪装成 BlockOnSlotRelation。

替身只伪造 I/O（FakeExplorer 脚本帧 / FakeMultiview / RecordingVision）；
归类、关联、复检判定全部复用生产实现（#1338 §6/§7 测试纪律）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.height.models import HeightRecordState
from embodied_agent.agent.observation.models import RelationState
from embodied_agent.agent.tasks.assembly.step import (
    CARRIED_CONFIRM_MAX_TRIES,
    AssemblyStepFailure,
    PlacementConfirmation,
)
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from robot_protocol.colors import to_en
from robot_protocol.workspace_keys import constellation_key

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
# tests/agent/height 目录入 sys.path（height_testkit.make_measurement 单一事实源）
sys.path.insert(0, str(Path(__file__).resolve().parent / "height"))
from height_testkit import make_measurement  # noqa: E402
from step_testkit import (  # noqa: E402
    TRAY_COLOR_PRIORS,
    FakeCompensation,
    FakeExplorer,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    make_executor,
    make_snapshot,
    recheck_frame,
    six_direct_slots,
    slot_obs,
    slot_priors,
    stack_carried_frame,
)
from test_assembly_step_order import make_motion  # noqa: E402
from testkit_data import tray_baseline_submission  # noqa: E402

_SESSION = "block-on-block-test"


class TestWorkspaceBlockOnBlock:
    """BlockOnBlockRelation 工作区面：独立表、不污染槽固连、异常与清理。"""

    def _ws(self) -> AssemblyWorkspace:
        return AssemblyWorkspace(FakeCompensation())

    def test_record_establishes_relation_and_queries(self):
        ws = self._ws()
        ws.record_block_on_block(top_instance_id="B_BLUE_1", support_instance_id="B_RED_1", reason="stacking_action")
        relation = ws.block_on_block_relation("B_BLUE_1")
        assert relation is not None
        assert relation.support_instance_id == "B_RED_1"
        assert relation.top_instance_id == "B_BLUE_1"
        assert ws.block_on_block_support("B_BLUE_1") == "B_RED_1"
        assert ws.block_on_block_supported("B_RED_1") == ("B_BLUE_1",)
        # 被叠方块不产生槽固连关系（不伪装成 BlockOnSlotRelation）
        assert ws.relation_for_block("B_BLUE_1") is None

    def test_reset_game_clears_relations(self):
        ws = self._ws()
        ws.record_block_on_block(top_instance_id="B_BLUE_1", support_instance_id="B_RED_1", reason="stacking_action")
        ws.reset_game()
        assert ws.block_on_block_relation("B_BLUE_1") is None
        assert ws.block_on_block_supported("B_RED_1") == ()

    def test_mark_anomalous_appends_evidence(self):
        ws = self._ws()
        ws.record_block_on_block(top_instance_id="B_BLUE_1", support_instance_id="B_RED_1", reason="stacking_action")
        ws.mark_block_on_block_anomalous(top_instance_id="B_BLUE_1", reason="placement_check_deviation")
        relation = ws.block_on_block_relation("B_BLUE_1")
        assert "placement_check_deviation" in relation.evidence_ids

    def test_mark_anomalous_without_relation_raises(self):
        ws = self._ws()
        with pytest.raises(KeyError):
            ws.mark_block_on_block_anomalous(top_instance_id="nope", reason="placement_check_deviation")

    def test_stack_does_not_pollute_slot_relations(self):
        """叠放不污染槽固连单一事实源：被叠块无槽关系、放置清单不重复派生、
        承载方块自己的槽固连不受影响。"""
        ws = self._ws()
        submission, profile = tray_baseline_submission(slot_priors())
        ws.record_tray_baseline(submission, profile=profile)
        # 红块先落槽黄托盘（槽固连）
        ws.register_instance_color("B_RED_1", to_en("红"))
        ws.record_block_on_slot(
            instance_id="B_RED_1", slot_id=constellation_key("tray", "黄"), reason="placement_action"
        )
        # 蓝块叠放到红块上（叠放独立表）
        ws.register_instance_color("B_BLUE_1", to_en("蓝"))
        ws.record_block_on_block(top_instance_id="B_BLUE_1", support_instance_id="B_RED_1", reason="stacking_action")

        assert ws.relation_for_block("B_RED_1").state is RelationState.CONFIRMED  # 承载槽固连不变
        assert ws.relation_for_block("B_BLUE_1") is None  # 被叠块无槽关系
        assert ws.placement_of("蓝") is None  # 被叠块不算「放入托盘」
        assert ws.placement_of("红") == "黄"  # 承载块仍按槽固连派生
        assert ws.placed_blocks() == (("红", "黄"),)  # 放置清单只从槽固连派生，不重复叠放
        assert ws.placed_exclusions() == (tray_prior("黄"),)  # 排除集仍来自槽固连基线
        assert ws.is_tray_occupied("黄") is True
        assert ws.is_tray_occupied("蓝") is False


def tray_prior(color_zh: str) -> tuple[float, float]:
    """黄槽基线先验（testkit_data 六槽网格真值，单一事实源）。"""
    return slot_priors()[constellation_key("tray", color_zh)]


class _Vision(VmHeightSeam):
    """最小视觉替身：高度组装 seam + 槽底接触高度存档口径（与复检 tiers 同款）。"""

    def slot_floor_touch_z(self):
        return 0.06


def _env(explorer: FakeExplorer):
    robot = RecordingRobot()
    ctx = StepEnv(robot, _Vision(), explorer=explorer)
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    return ctx


def _place_support(ctx, *, support_color: str, support_slot_color: str) -> str:
    """模拟前置步骤把承载方块落进槽（生产经 record_block_on_slot +
    register_instance_color；关联把该实例身份钉住，观测沿用同一 instance_id）。

    高度侧同步预置按该 ID 的视觉记录（对齐生产事实链：开局建档 ID = 放置时
    观测 ID = CONFIRMED 关系 ID——承载高度解析按 confirmed_id 查记录；S-P2-1
    修复后这是解析唯一命中的 key，目录不因新观测 ID 重测入槽块残留双记录）。
    """
    instance_id = f"B_{to_en(support_color)}_TRAY"
    ctx.workspace.register_instance_color(instance_id, to_en(support_color))
    ctx.workspace.record_block_on_slot(
        instance_id=instance_id, slot_id=constellation_key("tray", support_slot_color), reason="placement_action"
    )
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)  # 幂等开启（与 _execute_stack 同款）
    ctx.heights.record_multiview(
        session_id=_SESSION,
        measurement=make_measurement(instance_id=instance_id, color=to_en(support_color), height_m=0.030),
    )
    return instance_id


async def _execute_stack(ctx, explorer, *, block="黄", target="橙", support_slot_color="紫"):
    """以生产口径执行一条叠放指令（begin_step 冻结 → execute → end_step）。"""
    executor = make_executor(
        ctx.robot,
        ctx.vision,
        ctx.workspace,
        ctx.log,
        explorer=explorer,
        heights=ctx.heights,
        height_builder=ctx.height_builder,
    )
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)  # 幂等开启（生产一次/局）
    snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
    try:
        return await executor.execute(
            AssemblyTask(seq=1, block_color=block, target_kind="block", target_color=target),
            motion=make_motion(ctx),
            session_id=_SESSION,
            height_snapshot=snapshot,
        )
    finally:
        ctx.heights.end_step(session_id=_SESSION, step=1)


class TestStackExecution:
    """叠放单步执行（#1338 §6）：承载确认闸、目标侧重观测、携带确认、叠放复检。"""

    @pytest.mark.asyncio
    async def test_stack_establishes_block_on_block(self):
        """5+1 中的叠放步：源块抓取 → 目标侧重观测承载顶面 → 叠放 → 独立
        BlockOnBlockRelation，承载槽固连不变、被叠块不落槽。"""
        explorer = FakeExplorer(
            frames={
                "support_locate": [recheck_frame("橙", "紫")],  # 承载橙块在紫槽位
                "carried_recheck": [stack_carried_frame("黄", "橙", support_slot_color="紫")],
                "placement_check": [recheck_frame("黄", "紫")],  # 叠放后黄块在承载顶面
            },
            source_blocks=("YELLOW",),
        )
        ctx = _env(explorer)
        _place_support(ctx, support_color="橙", support_slot_color="紫")

        result = await _execute_stack(ctx, explorer)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        top_id = result.block_selection.instance_id
        # 独立叠放关系（不伪装成槽固连）
        relation = ctx.workspace.block_on_block_relation(top_id)
        assert relation is not None
        assert relation.support_instance_id is not None  # 承载 = 执行时解析的已确认落槽实例
        assert relation.established_by == "stacking_action"
        assert ctx.workspace.relation_for_block(top_id) is None  # 被叠块无槽固连
        # 承载方块槽固连不变，被叠块不算放入托盘
        assert ctx.workspace.placement_of("橙") == "紫"
        assert ctx.workspace.placement_of("黄") is None
        assert ctx.workspace.is_tray_occupied("紫") is True
        # 放置 z = 承载顶面（槽底 0.06 + 承载高 0.03）+ 被叠块高 0.03 = 0.12
        assert ctx.robot.places[0].z == pytest.approx(0.12)

    @pytest.mark.asyncio
    async def test_stack_requires_confirmed_support(self):
        """承载方块未确认落槽（无 CONFIRMED 槽固连）→ TARGET_UNRESOLVED 不叠放。"""
        explorer = FakeExplorer(source_blocks=("YELLOW",))
        ctx = _env(explorer)  # 未预置承载固连

        result = await _execute_stack(ctx, explorer)

        assert result.failure is AssemblyStepFailure.TARGET_UNRESOLVED
        assert "pick" not in ctx.robot.calls
        assert "place" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_anomalous_support_rejected_as_support(self):
        """承载方块槽固连为 ANOMALOUS（位置不可信）→ 不得作承载面（#1338 §六.1）。"""
        explorer = FakeExplorer(source_blocks=("YELLOW",))
        ctx = _env(explorer)
        support_id = _place_support(ctx, support_color="橙", support_slot_color="紫")
        ctx.workspace.mark_relation_anomalous(instance_id=support_id, reason="placement_check_deviation")

        result = await _execute_stack(ctx, explorer)

        assert result.failure is AssemblyStepFailure.TARGET_UNRESOLVED
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_carried_unconfirmed_keeps_lifted_and_fails_by_count(self):
        """目标侧照片看不到被携带块 → CARRIED_UNCONFIRMED：保持抬升不释放，
        按失败次数（非 wall-clock 超时）进入恢复——复核上限后该步明确失败。"""

        def no_carried_frame():
            # 六槽 + 承载橙块在紫槽位（承载可解析），但无被携带黄块
            slots = six_direct_slots()
            slots.append(slot_obs(to_en("橙"), TRAY_COLOR_PRIORS[to_en("紫")]))
            return make_snapshot(tray_slots=slots)

        explorer = FakeExplorer(default=no_carried_frame, source_blocks=("YELLOW",))
        ctx = _env(explorer)
        _place_support(ctx, support_color="橙", support_slot_color="紫")

        result = await _execute_stack(ctx, explorer)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        # 抬升不释放：抓取了但未放置（无 place 命令）
        assert "pick" in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        # 复核恰好 CARRIED_CONFIRM_MAX_TRIES 次（失败次数上限语义，非超时）
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == CARRIED_CONFIRM_MAX_TRIES
        # 失败路径不建立任何叠放关系（result 无测量记录）
        assert result.block_selection is None
        assert any(action == "carried_unconfirmed" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_stack_deviation_marks_block_on_block_anomalous(self):
        """叠放复检显著偏离：步仍成功，叠放关系标异常，承载槽固连不受影响。"""
        explorer = FakeExplorer(
            frames={
                "support_locate": [recheck_frame("橙", "紫")],
                "carried_recheck": [stack_carried_frame("黄", "橙", support_slot_color="紫")],
                "placement_check": [recheck_frame("黄", "紫", offset_xy=(0.04, 0.0))],  # 偏离 40mm
            },
            source_blocks=("YELLOW",),
        )
        ctx = _env(explorer)
        support_id = _place_support(ctx, support_color="橙", support_slot_color="紫")

        result = await _execute_stack(ctx, explorer)

        assert result.failure is None  # 步仍成功
        assert result.confirmation is PlacementConfirmation.ANOMALOUS
        assert result.anomaly_reason == "deviation"
        top_id = result.block_selection.instance_id
        relation = ctx.workspace.block_on_block_relation(top_id)
        assert relation is not None
        assert "placement_check_deviation" in relation.evidence_ids
        # 承载方块槽固连不受叠放异常影响
        assert ctx.workspace.relation_for_block(support_id).state is RelationState.CONFIRMED
        assert any(action == "stack_placement_anomaly" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_stack_does_not_create_slot_relation(self):
        """叠放完成不产生 BlockOnSlotRelation（不伪装成槽固连，放置清单不重复派生）。"""
        explorer = FakeExplorer(
            frames={
                "support_locate": [recheck_frame("橙", "紫")],
                "carried_recheck": [stack_carried_frame("黄", "橙", support_slot_color="紫")],
                "placement_check": [recheck_frame("黄", "紫")],
            },
            source_blocks=("YELLOW",),
        )
        ctx = _env(explorer)
        _place_support(ctx, support_color="橙", support_slot_color="紫")

        result = await _execute_stack(ctx, explorer)

        assert result.failure is None
        top_id = result.block_selection.instance_id
        assert ctx.workspace.relation_for_block(top_id) is None
        # 放置清单仍只含承载（槽固连派生），被叠块不进入
        assert {color for color, _tray in ctx.workspace.placed_blocks()} == {"橙"}
        assert ctx.workspace.placed_exclusions() == (tray_prior("紫"),)

    @pytest.mark.asyncio
    async def test_support_identity_unified_across_catalog_relation(self):
        """承载身份统一定位（S-P2-1）：叠放步高度解析/建档/关系 key 一致。

        放置失效使承载块重观测携带新观测 ID，但承载高度解析在 ``_resolve_or_ensure``
        前统一回 CONFIRMED 关系 ID——叠放关系 support_instance_id、高度目录记录
        key（开局建档 ID = 放置时观测 ID = CONFIRMED 关系 ID）落在同一 ID，
        目录不存在承载块第二身份记录（同一物理块不双身份）。
        """
        explorer = FakeExplorer(
            frames={
                "support_locate": [recheck_frame("橙", "紫")],
                "carried_recheck": [stack_carried_frame("黄", "橙", support_slot_color="紫")],
                "placement_check": [recheck_frame("黄", "紫")],
            },
            source_blocks=("YELLOW",),
        )
        ctx = _env(explorer)
        support_id = _place_support(ctx, support_color="橙", support_slot_color="紫")

        result = await _execute_stack(ctx, explorer)

        assert result.failure is None
        # 叠放关系承载 ID = CONFIRMED 关系 ID（不是重观测带来的新观测 ID）
        top_id = result.block_selection.instance_id
        relation = ctx.workspace.block_on_block_relation(top_id)
        assert relation is not None
        assert relation.support_instance_id == support_id
        # 高度目录：承载块只存在该 ID 的 VALID 记录（无新观测 ID 的第二身份）
        records = [r for r in ctx.heights.snapshot(_SESSION).records if r.color == "ORANGE"]
        assert len(records) == 1
        assert records[0].instance_id == support_id
        assert records[0].state is HeightRecordState.VALID
