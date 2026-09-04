# SPDX-License-Identifier: Apache-2.0
"""复检四档（#1333 W3b-B2 复检重定义）：单步链路 placement_check 帧比对行为锁。

档 1 槽位容差内有预期色候选 → CONFIRMED；档 2 看不到块色候选（推定遮挡）→
INDETERMINATE 且固连关系不撤销；档 3 显著偏离 → ANOMALOUS + 关系标异常 +
步仍成功（failure=None）；档 4 偏离超滑出口径 → ANOMALOUS + 滑出排除集写入。
另锁触发路径：位置偏离 → resolve_from_observation FOLLOW 后放置坐标 = 偏移后
的槽位置（B2f 恢复：跟随提交后基线随 M 传播）；AMBIGUITY FOLLOW 后放置
坐标 = 裁决选中的托盘候选。

替身只伪造 I/O（FakeExplorer 脚本帧 / FakeMultiview 恒有效测量 / RecordingVision
高度 seam）；归类、触发判定、裁决全部复用生产实现；托盘几何真值复用
assessment_testkit（单一事实源）。
"""

from __future__ import annotations

import sys
from dataclasses import replace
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
    carried_tray_frame,
    make_executor,
    make_follower,
    make_snapshot,
    recheck_frame,
    six_direct_slots,
    slot_obs,
    slot_priors,
)
from test_assembly_step_order import make_motion  # noqa: E402
from testkit_data import tray_baseline_submission  # noqa: E402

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
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    ctx.follower = make_follower(ctx.workspace)
    return ctx


async def _execute(ctx, explorer: FakeExplorer, *, block="红", target="黄", step=1):
    """生产口径执行一步：begin_step 冻结高度快照 → execute → end_step（#1362）。"""
    executor = make_executor(
        ctx.robot,
        ctx.vision,
        ctx.workspace,
        ctx.log,
        follower=ctx.follower,
        explorer=explorer,
        heights=ctx.heights,
        height_builder=ctx.height_builder,
    )
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)  # 幂等开启（多步直调共用，生产一次/局）
    snapshot = ctx.heights.begin_step(session_id=_SESSION, step=step)
    try:
        return await executor.execute(
            AssemblyTask(seq=step, block_color=block, target_kind="tray", target_color=target),
            motion=make_motion(ctx),
            session_id=_SESSION,
            height_snapshot=snapshot,
        )
    finally:
        ctx.heights.end_step(session_id=_SESSION, step=step)


class TestRecheckTiers:
    """复检四档各一用例（帧脚本驱动 placement_check，其余链路恒常）。"""

    @pytest.mark.asyncio
    async def test_tier1_block_on_slot_confirms(self):
        """档 1：黄槽位置有红候选（块盖在槽上）→ CONFIRMED，关系 CONFIRMED。"""
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        assert result.anomaly_reason is None
        # 实例身份来自观察链发布实例（#1362：不再由多目 fake 派生），公开结果取
        relation = ctx.workspace.relation_for_block(result.block_selection.instance_id)
        assert relation is not None and relation.state is RelationState.CONFIRMED

    @pytest.mark.asyncio
    async def test_tier2_block_invisible_stays_indeterminate(self):
        """档 2：看不到块色候选（纯块色青块，帧内无青观测）→ INDETERMINATE 且关系仍 CONFIRMED。"""
        explorer = FakeExplorer(
            frames={
                "carried_recheck": [carried_tray_frame("青", "蓝")],  # 携带复核确认被携带青块可见
            },
            default=lambda: recheck_frame("青", "蓝", block_on_slot=False),
            source_blocks=("CYAN",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="青", target="蓝")

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.INDETERMINATE
        assert result.anomaly_reason is None
        # 不撤销不播报：关系保持 CONFIRMED（占用保护在，派生排除圆心 = 蓝槽基线）
        relation = ctx.workspace.relation_for_block(result.block_selection.instance_id)
        assert relation is not None and relation.state is RelationState.CONFIRMED
        assert ctx.workspace.placed_exclusions() == (TRAY_COLOR_PRIORS["BLUE"],)

    @pytest.mark.asyncio
    async def test_tier3_deviation_marks_anomalous_but_step_succeeds(self):
        """档 3：红候选落在黄槽外 40mm（>容差 <滑出）→ ANOMALOUS/deviation，
        关系标异常、步仍成功（failure=None）、不进排除集。"""
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄", offset_xy=(0.04, 0.0))],
                # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None  # 步仍成功
        assert result.confirmation is PlacementConfirmation.ANOMALOUS
        assert result.anomaly_reason == "deviation"
        relation = ctx.workspace.relation_for_block(result.block_selection.instance_id)
        assert relation is not None and relation.state is RelationState.ANOMALOUS
        assert "placement_check_deviation" in relation.evidence_ids
        assert ctx.workspace.placed_exclusions() == ()  # anomalous 不进排除集
        assert any(action == "placement_anomaly" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_tier4_slideout_writes_exclusion(self):
        """档 4：青候选距蓝槽 200mm（>滑出口径 150mm，纯块色无槽色同色干扰）→
        ANOMALOUS/slideout，滑出位置写入排除集（世界固定点）。"""
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("青", "蓝", offset_xy=(0.20, 0.0))],
                # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带青块可见
                "carried_recheck": [carried_tray_frame("青", "蓝")],
            },
            source_blocks=("CYAN",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="青", target="蓝")

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.ANOMALOUS
        assert result.anomaly_reason == "slideout"
        relation = ctx.workspace.relation_for_block(result.block_selection.instance_id)
        assert relation is not None and relation.state is RelationState.ANOMALOUS
        # 滑出候选圆心 = 蓝槽 + 200mm 偏移（世界固定点；anomalous 关系不派生圆心）
        blue = TRAY_COLOR_PRIORS["BLUE"]
        assert ctx.workspace.placed_exclusions() == ((blue[0] + 0.20, blue[1]),)


class TestTriggeredAdjudicationPath:
    """触发路径：位置偏离/歧义触发 → resolve_from_observation 全板锚点裁决 FOLLOW。

    B2f 恢复位置偏离跟随：锚点无容差就近配对（每槽取解释色离基线先验最近的
    候选），板平移 30mm（>25mm 触发阈值、>20mm 槽匹配容差）时六槽锚点同步
    偏移，最小二乘解出平移 M、提交后基线随 M 传播。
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
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                # 携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            default=tray_locate_frame,
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        # 放置坐标 = 裁决选中的真黄槽（残留候选被板几何排除）
        assert ctx.robot.places[0].x == pytest.approx(_YELLOW[0], abs=1e-9)
        assert ctx.robot.places[0].y == pytest.approx(_YELLOW[1], abs=1e-9)

    @pytest.mark.asyncio
    async def test_position_deviation_follows_board_translation(self):
        """板平移 30mm（>25mm 触发阈值、>20mm 槽匹配容差）：位置偏离触发 →
        六槽锚点同步偏移 → M=平移 30mm 经补偿持久化提交、基线随 M 传播 →
        放置坐标 = 偏移后的槽位置；复检在传播后的基线上照常 CONFIRMED。"""
        offset = (0.03, 0.0)

        def tray_locate_frame():
            return make_snapshot(tray_slots=six_direct_slots(offset_xy=offset))

        def placement_check_frame():
            # 复检帧六槽与块候选同偏移（板已动，块落偏移后槽位的物理一致形态）
            slots = six_direct_slots(offset_xy=offset)
            slots.append(slot_obs("RED", (_YELLOW[0] + offset[0], _YELLOW[1] + offset[1])))
            return make_snapshot(tray_slots=slots)

        explorer = FakeExplorer(
            frames={
                "placement_check": [placement_check_frame()],
                # 携带复核（#1338 §6 tray 路径）：板已随 M 平移，目标侧照片确认
                # 被携带红块可见（offset 槽位 + 红候选，物理一致）
                "carried_recheck": [placement_check_frame()],
            },
            default=tray_locate_frame,
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        # 跟随提交链走通：补偿持久化记录到 M（平移 30mm），先验随 M 传播
        assert len(ctx.compensation.follows) == 1
        assert ctx.compensation.follows[0].dx_m == pytest.approx(offset[0], abs=1e-6)
        assert ctx.compensation.follows[0].dy_m == pytest.approx(offset[1], abs=1e-6)
        # 放置目标 = 偏移后的槽位置（裁决选中的托盘候选）
        assert ctx.robot.places[0].x == pytest.approx(_YELLOW[0] + offset[0], abs=1e-9)
        assert ctx.robot.places[0].y == pytest.approx(_YELLOW[1] + offset[1], abs=1e-9)


class TestGuardRails:
    """不变量守卫：接线缺失显式报错。"""

    @pytest.mark.asyncio
    async def test_unwired_follower_with_trigger_raises(self):
        """触发但 follower 未接线 = 装配错误显式 RuntimeError（不静默跳过裁决）。"""
        offset = (0.03, 0.0)
        explorer = FakeExplorer(
            default=lambda: make_snapshot(tray_slots=six_direct_slots(offset_xy=offset)),
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        ctx.follower = None  # 未接线

        with pytest.raises(RuntimeError, match="BoardPoseFollower"):
            await _execute(ctx, explorer)

    @pytest.mark.asyncio
    async def test_snapshot_without_classification_raises(self):
        """发布快照未携带场景分类（explorer 版本不匹配）→ 不变量守卫显式
        RuntimeError（#1373：follower 直消费发布分类，缺失即装配错误）。"""

        class _StrippedClassificationExplorer(FakeExplorer):
            """替身同步观察口：发布快照剥离 classification（模拟旧版 explorer）。"""

            async def observe_at_current(self, *, site, stage, session_id, roles):
                snapshot = await super().observe_at_current(site=site, stage=stage, session_id=session_id, roles=roles)
                return replace(snapshot, classification=None)

        explorer = _StrippedClassificationExplorer(source_blocks=("RED",))
        ctx = _env(explorer)

        with pytest.raises(RuntimeError, match="未携带场景分类"):
            await _execute(ctx, explorer)

    @pytest.mark.asyncio
    async def test_baseline_missing_fails_safely_before_pick(self):
        """未 bootstrap（无基线）直接执行单步：归类 unresolved（基线未建），
        源块单帧定位零实体 → BLOCK_NOT_FOUND 安全失败，不抓不放（调用序破坏
        在源块定位即暴露——旧链路走到复检才报"六槽完整"，#1362 后前置）。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]}, source_blocks=("RED",))
        ctx = _env(explorer)
        ctx.workspace.reset_game()  # 清掉基线（模拟未 bootstrap）

        result = await _execute(ctx, explorer)

        assert result.failure is AssemblyStepFailure.BLOCK_NOT_FOUND
        assert "pick" not in ctx.robot.calls
        assert "place" not in ctx.robot.calls


def test_slideout_constant_matches_spec():
    """滑出口径常量锁：0.15m（未校准，#1351 实测后调）。"""
    from embodied_agent.agent.tasks.assembly.step import _SLIDEOUT_M

    assert _SLIDEOUT_M == 0.15


def test_slot_key_routing_unchanged():
    """抓放链路不动锁：槽键 = 英文缝键（tray_key 补偿路由口径）。"""
    assert WorkspaceObject.tray("黄").constellation_key == constellation_key("tray", "黄")
    assert AssemblyStepFailure.TRAY_NOT_FOUND.value == "tray_not_found"
