# SPDX-License-Identifier: Apache-2.0
"""复检四档（#1333 W3b-B2 复检重定义）：单步链路 placement_check 帧比对行为锁。

档 1 槽位容差内有预期色候选 → CONFIRMED；档 2 看不到块色候选（推定遮挡）→
INDETERMINATE 且固连关系不撤销；档 3 显著偏离 → ANOMALOUS + 关系标异常 +
步仍成功（failure=None）；档 4 偏离超滑出口径 → ANOMALOUS + 滑出排除集写入。
另锁触发路径：位置偏离 → resolve_from_classification FOLLOW 后放置坐标 = 裁决
选中的托盘候选。

替身只伪造 I/O（FakeExplorer 脚本帧 / FakeMultiview 恒有效测量 / RecordingVision
高度 seam）；归类、触发判定、裁决全部复用生产实现；托盘几何真值复用
assessment_testkit（单一事实源）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.observation.models import RelationState
from embodied_agent.agent.tasks.assembly.step import AssemblyStepFailure, PlacementConfirmation
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from robot_protocol.workspace_keys import constellation_key

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    TRAY_COLOR_PRIORS,
    FakeExplorer,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    make_executor,
    make_follower,
    make_snapshot,
    recheck_frame,
    six_direct_slots,
    slot_obs,
    slot_priors,
)
from test_assembly_step_order import make_motion  # noqa: E402
from testkit_data import tray_baseline_snapshot  # noqa: E402

_SESSION = "recheck-test"
# 黄槽真值（testkit_data 六槽网格：红(0.30,0.40) 起、槽距 85mm、黄在第 3 列）
_YELLOW = TRAY_COLOR_PRIORS["YELLOW"]


class _Vision(VmHeightSeam):
    """最小视觉替身：高度组装 seam + 槽底接触高度存档口径。"""

    def slot_floor_touch_z(self):
        return 0.06


def _env(explorer: FakeExplorer):
    robot = RecordingRobot()
    ctx = StepEnv(robot, _Vision(), explorer=explorer)
    # 生产调用序：runner.start() 的 explorer.discover bootstrap 建基线（测试等价预置）
    ctx.workspace.record_tray_baseline(tray_baseline_snapshot(slot_priors()))
    ctx.follower = make_follower(ctx.workspace)
    return ctx


def _execute(ctx, explorer: FakeExplorer, *, block="红", target="黄"):
    executor = make_executor(
        ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, explorer=explorer
    )
    return executor.execute(
        AssemblyTask(seq=1, block_color=block, target_color=target),
        motion=make_motion(ctx),
        session_id=_SESSION,
    )


class TestRecheckTiers:
    """复检四档各一用例（帧脚本驱动 placement_check，其余链路恒常）。"""

    @pytest.mark.asyncio
    async def test_tier1_block_on_slot_confirms(self):
        """档 1：黄槽位置有红候选（块盖在槽上）→ CONFIRMED，关系 CONFIRMED。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]})
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        assert result.anomaly_reason is None
        relation = ctx.workspace.relation_for_block("MV-fake-RED0001")
        assert relation is not None and relation.state is RelationState.CONFIRMED

    @pytest.mark.asyncio
    async def test_tier2_block_invisible_stays_indeterminate(self):
        """档 2：看不到块色候选（纯块色青块，帧内无青观测）→ INDETERMINATE 且关系仍 CONFIRMED。"""
        explorer = FakeExplorer(default=lambda: recheck_frame("青", "蓝", block_on_slot=False))
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="青", target="蓝")

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.INDETERMINATE
        assert result.anomaly_reason is None
        # 不撤销不播报：关系保持 CONFIRMED（占用保护在，派生排除圆心 = 蓝槽基线）
        relation = ctx.workspace.relation_for_block("MV-fake-CYAN0001")
        assert relation is not None and relation.state is RelationState.CONFIRMED
        assert ctx.workspace.placed_exclusions() == (TRAY_COLOR_PRIORS["BLUE"],)

    @pytest.mark.asyncio
    async def test_tier3_deviation_marks_anomalous_but_step_succeeds(self):
        """档 3：红候选落在黄槽外 40mm（>容差 <滑出）→ ANOMALOUS/deviation，
        关系标异常、步仍成功（failure=None）、不进排除集。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄", offset_xy=(0.04, 0.0))]})
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None  # 步仍成功
        assert result.confirmation is PlacementConfirmation.ANOMALOUS
        assert result.anomaly_reason == "deviation"
        relation = ctx.workspace.relation_for_block("MV-fake-RED0001")
        assert relation is not None and relation.state is RelationState.ANOMALOUS
        assert "placement_check_deviation" in relation.evidence_ids
        assert ctx.workspace.placed_exclusions() == ()  # anomalous 不进排除集
        assert any(action == "placement_anomaly" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_tier4_slideout_writes_exclusion(self):
        """档 4：青候选距蓝槽 200mm（>滑出口径 150mm，纯块色无槽色同色干扰）→
        ANOMALOUS/slideout，滑出位置写入排除集（世界固定点）。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("青", "蓝", offset_xy=(0.20, 0.0))]})
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="青", target="蓝")

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.ANOMALOUS
        assert result.anomaly_reason == "slideout"
        relation = ctx.workspace.relation_for_block("MV-fake-CYAN0001")
        assert relation is not None and relation.state is RelationState.ANOMALOUS
        # 滑出候选圆心 = 蓝槽 + 200mm 偏移（世界固定点；anomalous 关系不派生圆心）
        blue = TRAY_COLOR_PRIORS["BLUE"]
        assert ctx.workspace.placed_exclusions() == ((blue[0] + 0.20, blue[1]),)


class TestTriggeredAdjudicationPath:
    """触发路径：resolve_from_classification FOLLOW 后放置坐标 = 裁决选中的托盘候选。

    注：位置偏离触发（>25mm）在 v2 锚点口径下 FOLLOW 数学不可达——classify 的
    槽匹配容差（20mm）小于位置触发阈值（25mm），板偏超容差时锚点全部转
    propagated、裁决必中止（unreconstructable，安全不放置）。FOLLOW 语义经
    AMBIGUITY（板未动、同色多候选）路径锁定；位置偏离路径锁中止行为。
    """

    @pytest.mark.asyncio
    async def test_ambiguity_follow_places_at_adjudicated_tray(self):
        """同色双候选（真黄槽 + 40mm 外残留块）：AMBIGUITY 触发 → 全板锚点
        拟合（板未动）→ 裁决选中板几何上的真黄槽，放置坐标 = 真槽位置。"""
        residual_offset = 0.04

        def tray_locate_frame():
            slots = six_direct_slots()
            slots.append(slot_obs("YELLOW", (_YELLOW[0] + residual_offset, _YELLOW[1])))
            return make_snapshot(tray_slots=slots)

        explorer = FakeExplorer(
            frames={"placement_check": [recheck_frame("红", "黄")]},
            default=tray_locate_frame,
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        # 放置坐标 = 裁决选中的真黄槽（残留候选被板几何排除）
        assert ctx.robot.places[0].x == pytest.approx(_YELLOW[0], abs=1e-9)
        assert ctx.robot.places[0].y == pytest.approx(_YELLOW[1], abs=1e-9)

    @pytest.mark.asyncio
    async def test_position_deviation_aborts_when_anchors_lost(self):
        """板平移 30mm（> 槽匹配容差）：锚点全部 propagated → 裁决不可重建 →
        TRAY_POSE_UNCERTAIN/unreconstructable，不放置不毒化。"""
        offset = (0.03, 0.0)

        def tray_locate_frame():
            return make_snapshot(tray_slots=six_direct_slots(offset_xy=offset))

        explorer = FakeExplorer(default=tray_locate_frame)
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason.value == "unreconstructable"
        assert ctx.robot.places == []
        assert not any(ctx.workspace.is_tray_occupied(c) for c in ("红", "橙", "黄", "绿", "蓝", "紫"))


class TestGuardRails:
    """不变量守卫：接线缺失显式报错。"""

    @pytest.mark.asyncio
    async def test_unwired_follower_with_trigger_raises(self):
        """触发但 follower 未接线 = 装配错误显式 RuntimeError（不静默跳过裁决）。"""
        offset = (0.03, 0.0)
        explorer = FakeExplorer(default=lambda: make_snapshot(tray_slots=six_direct_slots(offset_xy=offset)))
        ctx = _env(explorer)
        ctx.follower = None  # 未接线

        with pytest.raises(RuntimeError, match="BoardPoseFollower"):
            await _execute(ctx, explorer)

    @pytest.mark.asyncio
    async def test_baseline_missing_fails_explicitly_at_recheck(self):
        """未 bootstrap（无基线）直接执行单步：复检槽位缺失显式报错（调用序破坏）。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]})
        ctx = _env(explorer)
        ctx.workspace.reset_game()  # 清掉基线（模拟未 bootstrap）

        with pytest.raises(RuntimeError, match="六槽完整"):
            await _execute(ctx, explorer)


def test_slideout_constant_matches_spec():
    """滑出口径常量锁：0.15m（未校准，#1351 实测后调）。"""
    from embodied_agent.agent.tasks.assembly.step import _SLIDEOUT_M

    assert _SLIDEOUT_M == 0.15


def test_slot_key_routing_unchanged():
    """抓放链路不动锁：槽键 = 英文缝键（tray_key 补偿路由口径）。"""
    assert WorkspaceObject.tray("黄").constellation_key == constellation_key("tray", "黄")
    assert AssemblyStepFailure.TRAY_NOT_FOUND.value == "tray_not_found"
