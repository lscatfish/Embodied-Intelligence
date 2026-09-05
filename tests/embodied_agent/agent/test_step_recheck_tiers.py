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
from embodied_agent.agent.tasks.assembly.step import (
    SLOT_BLOCK_HEIGHT_GATE_M,
    AssemblyStepFailure,
    PlacementConfirmation,
)
from embodied_agent.agent.workspace import AssemblyWorkspace, BoardAbortReason, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import ObservationSnapshot
from robot_protocol.colors import to_en
from robot_protocol.workspace_keys import constellation_key

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    TRAY_COLOR_PRIORS,
    FakeExplorer,
    FakeMultiview,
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


def _env(explorer: FakeExplorer, multiview=None):
    robot = RecordingRobot()
    ctx = StepEnv(robot, _Vision(), explorer=explorer, multiview=multiview)
    # 生产调用序：runner.start() 的 explorer.bootstrap_tray 建基线（测试等价预置）
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    ctx.follower = make_follower(ctx.workspace)
    return ctx


async def _execute(ctx, explorer: FakeExplorer, *, block="红", target="黄", step=1, target_kind="tray"):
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
            AssemblyTask(seq=step, block_color=block, target_kind=target_kind, target_color=target),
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
    async def test_baseline_missing_fails_safely(self):
        """未 bootstrap（无基线）直接执行单步：#1398 新顺序下源区定位最先采帧，
        无基线时整帧解释不可信（归类产不出块实体）→ 源区定位即安全失败
        BLOCK_NOT_FOUND，不抓不放（不消费恒等传播的旧基线坐标）。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]}, source_blocks=("RED",))
        ctx = _env(explorer)
        ctx.workspace.reset_game()  # 清掉基线（模拟未 bootstrap）

        result = await _execute(ctx, explorer, block="红", target="黄")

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


class DisambigMultiview(FakeMultiview):
    """#1339 W4 消歧探测替身：按候选位置注入顶面接触高度（物块 = 槽底 + 30mm）。

    只伪造 I/O 边界——顶面高度语义由用例注入，判别数学（顶面 − 槽底 ≥
    ``SLOT_BLOCK_HEIGHT_GATE_M``）在 step 生产常量；未注入位置（如源块补测）
    走缺省裸槽高度（0.06 = 槽底基准），status_by_xy 注入失败态的候选按
    unresolved 回放（探测失败场景）。
    """

    def __init__(self, *, contact_by_xy=None, status_by_xy=None):
        super().__init__()
        self._contact_by_xy = contact_by_xy or {}
        self._status_by_xy = status_by_xy or {}
        # 请求实例留痕（calls 只记色名 #1362 口径；探测身份断言需实例级请求）
        self.requests: list = []

    async def measure_instance(self, *, instance, waypoint, stations, motion, exclude_near=()):
        self.requests.append(instance)
        status = self._status_by_xy.get(instance.center_xy_m, "valid")
        self._status = status
        if status == "valid" and instance.center_xy_m in self._contact_by_xy:
            self._contact_z = self._contact_by_xy[instance.center_xy_m]
        return await super().measure_instance(
            instance=instance, waypoint=waypoint, stations=stations, motion=motion, exclude_near=exclude_near
        )


def _conflict_frame(color: str):
    """目标色双候选都落槽容差（不对称 +14/−2mm，无黑框/遮挡）→ 生产归类产
    SlotBlockConflict。

    距离差 12mm（+14 与 −2 相对槽预测的距离差）≥ 容差一半（10mm）：档案联合
    匹配（``match_slots_to_profile`` 第二轮）才能选出最近锚点走 ok——classify
    的容差命中判定才进入「同色双候选都落容差」冲突窗口；对称紧密的双候选（距离
    差 < 容差一半）在 match 语境整体降级（板解释失败域，#1331 §七.6 不猜测），
    不属于本票冲突窗口（step 消费只在 conflict 产出时触发多目）。+14mm 侧为
    物块候选（离槽心更远）、−2mm 侧为真实槽位候选（更近）。
    """
    color_en = to_en(color)
    slots = [slot for slot in six_direct_slots() if slot.color != color_en]
    base = TRAY_COLOR_PRIORS[color_en]
    slots.append(slot_obs(color_en, (base[0] + 0.014, base[1])))
    slots.append(slot_obs(color_en, (base[0] - 0.002, base[1])))
    return make_snapshot(tray_slots=slots)


def _conflict_carry_frame(color: str, carried: str = "红") -> ObservationSnapshot:
    """冲突帧 + 目标侧可见被携带块（#1398 目标侧只采携带单帧）：六槽冲突帧追加
    携带块世界候选（远离冲突槽预测位，不影响槽解释）。"""
    base = TRAY_COLOR_PRIORS[to_en(color)]
    slots = _conflict_frame(color).tray_slots + (slot_obs(to_en(carried), (base[0], base[1] + 0.05)),)
    return make_snapshot(tray_slots=slots)


class TestSlotBlockDisambiguation:
    """同色槽/物块高度辅助消歧（#1339 W4 决议七）：分类 conflicts → 目标侧双候选
    顶面探测（未释放前）→ 一物块一裸槽放行择主；探测失败/高度同判 = 安全失败
    TRAY_POSE_UNCERTAIN 不释放不消费旧坐标。"""

    @pytest.mark.parametrize("target", ["黄", "蓝"])
    @pytest.mark.asyncio
    async def test_one_block_one_slot_selects_bare_slot(self, target):
        """验收「槽+同色物块（高度可分离）」：双候选都触发一次顶面探测（probe:
        临时实例身份），一判物块（顶面差 30mm）一判裸槽（≈槽底）→ 择主取裸槽
        候选正常放行。参数化目标色（黄/蓝）——不依赖颜色顺序。#1398 起冲突帧在
        目标侧携带单帧消费（旧 tray_locate 帧退役）。"""
        color_en = to_en(target)
        base = TRAY_COLOR_PRIORS[color_en]
        multiview = DisambigMultiview(
            contact_by_xy={
                (base[0] + 0.014, base[1]): 0.090,  # 顶面 − 槽底 = 30mm ≥ 闸 → 物块
                (base[0] - 0.002, base[1]): 0.060,  # ≈ 槽底 → 裸槽
            }
        )
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", target)],
                # 目标侧携带单帧 = 冲突帧 + 被携带块可见
                "carried_recheck": [_conflict_carry_frame(target)],
            },
            source_blocks=("RED",),
        )
        ctx = _env(explorer, multiview)
        result = await _execute(ctx, explorer, block="红", target=target)

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        # 放置目标由携带复核帧消歧后的裸槽候选刷新（#1339 W4：择主取裸槽候选位置，
        # #1338 §6 不沿用抓取前旧坐标；携带帧即冲突帧，目标 = 裸槽候选 −2mm）
        assert ctx.robot.places[0].x == pytest.approx(base[0] - 0.002, abs=1e-9)
        assert ctx.robot.places[0].y == pytest.approx(base[1], abs=1e-9)
        # 双候选各触发一次顶面探测（probe: 临时身份；不登记实例——观察链外）
        probes = [req for req in multiview.requests if req.instance_id.startswith("probe:")]
        assert len(probes) == 2
        assert {req.center_xy_m for req in probes} == {(base[0] + 0.014, base[1]), (base[0] - 0.002, base[1])}
        assert any(action == "slot_block_disambiguated" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_same_verdict_all_blocks_fails_safely(self):
        """验收「同高（不确定度重叠）」：两候选顶面都显著高于槽底（同判物块）→
        消歧未决不强行分类：TRAY_POSE_UNCERTAIN（MISIDENTIFICATION）、已抓取
        不释放（不消费旧坐标）。"""
        color_en = to_en("黄")
        base = TRAY_COLOR_PRIORS[color_en]
        multiview = DisambigMultiview(
            contact_by_xy={
                (base[0] + 0.014, base[1]): 0.090,
                (base[0] - 0.002, base[1]): 0.090,
            }
        )
        explorer = FakeExplorer(
            frames={"carried_recheck": [_conflict_carry_frame("黄")]},
            source_blocks=("RED",),
        )
        ctx = _env(explorer, multiview)
        result = await _execute(ctx, explorer, block="红", target="黄")

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason is BoardAbortReason.MISIDENTIFICATION
        assert "pick" in ctx.robot.calls  # 已抓取（源区定位先于目标侧冲突消歧）
        assert "place" not in ctx.robot.calls
        assert len([req for req in multiview.requests if req.instance_id.startswith("probe:")]) == 2

    @pytest.mark.asyncio
    async def test_probe_failure_fails_safely(self):
        """验收「测量失败」：两候选探测都失败（多目质量闸不过 → None）→ 消歧未决
        安全失败 TRAY_POSE_UNCERTAIN，不重试不兜底。"""
        color_en = to_en("蓝")
        base = TRAY_COLOR_PRIORS[color_en]
        multiview = DisambigMultiview(
            status_by_xy={
                (base[0] + 0.014, base[1]): "unresolved",
                (base[0] - 0.002, base[1]): "unresolved",
            }
        )
        explorer = FakeExplorer(
            frames={"carried_recheck": [_conflict_carry_frame("蓝")]},
            source_blocks=("RED",),
        )
        ctx = _env(explorer, multiview)
        result = await _execute(ctx, explorer, block="红", target="蓝")

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason is BoardAbortReason.MISIDENTIFICATION
        assert "pick" in ctx.robot.calls
        assert "place" not in ctx.robot.calls

    def test_no_ai_dependency_structural(self):
        """结构性断言：消歧链路零 AI 依赖——step 窄依赖（robot/vision/workspace/
        log/cancel/sites/explorer/heights/height_builder/follower）无 AI 缝，冲突
        触发与探测是确定性判定（不经大模型，验收「不调用大模型」）。"""
        executor = make_executor(
            RecordingRobot(),
            _Vision(),
            AssemblyWorkspace(None),
            lambda *_args: None,
        )
        assert not hasattr(executor, "_ai")
        assert not hasattr(executor, "ai")


def test_slot_block_height_gate_constant():
    """同色槽/块高度判别下限常量锁：15mm（显著低于块高 28mm、高于印刷面 ~0，
    未校准待 #1351 实测）。"""
    assert SLOT_BLOCK_HEIGHT_GATE_M == 0.015


# ─── W6 板状态三态复核闸接（#1380/#1373：recheck_board_state 单点判定消费） ───


class TestBoardRecheckGate:
    """W6 三态闸接线（issue #1381 行为句）：携带复核/承载定位消费发布分类前先过
    ``_board_recheck_gate``——UNCHANGED 复用目标、MOVED 观察链提交后按新基线重算
    放行、INCONSISTENT 安全失败不消费旧坐标；传播槽（propagated）即全槽遮挡场景
    的放置目标（遮挡不等于空槽）。

    帧构造只伪造 I/O（FakeExplorer 脚本帧），归类/三态判定/择主全部复用生产
    实现（板先拟合、board_motion_verdict、recheck_board_state）。
    """

    _MOVE = (0.010, 0.0)  # 板平移 10mm：显著（>3σ 判据）但低于位置触发阈值 25mm

    @staticmethod
    def _moved_frame():
        """六槽直接观测整体平移 10mm（无块候选）→ 发布分类 M 显著（MOVED）。"""
        return make_snapshot(tray_slots=six_direct_slots(offset_xy=TestBoardRecheckGate._MOVE))

    @staticmethod
    def _moved_carry_frame(carried: str, tray: str):
        """移动后携带复核帧：六槽平移 10mm + 被携带块候选落新黄槽位（可见）。"""
        slots = six_direct_slots(offset_xy=TestBoardRecheckGate._MOVE)
        base = TRAY_COLOR_PRIORS[to_en(tray)]
        slots.append(
            slot_obs(to_en(carried), (base[0] + TestBoardRecheckGate._MOVE[0], base[1] + TestBoardRecheckGate._MOVE[1]))
        )
        return make_snapshot(tray_slots=slots)

    @staticmethod
    def _occluded_frame():
        """目标色槽全遮挡帧：其余 5 槽直接观测随板平移 10mm、目标色帧内缺席 →
        发布分类目标色槽 = propagated（板先拟合传播到新位姿，可靠固连锚点在场）。"""
        return make_snapshot(
            tray_slots=[
                slot_obs(color, (xy[0] + TestBoardRecheckGate._MOVE[0], xy[1] + TestBoardRecheckGate._MOVE[1]))
                for color, xy in TRAY_COLOR_PRIORS.items()
                if color != "YELLOW"
            ]
        )

    @staticmethod
    def _inconsistent_frame():
        """半槽移位 50mm（3v3 构型对半分裂，不可由同一刚体解释）→ 发布分类
        status=inconsistent（PROFILE_MISMATCH 语义，不消费任何坐标）。"""
        rebuilt = []
        for slot in six_direct_slots():
            if slot.color in ("GREEN", "BLUE", "PURPLE"):
                rebuilt.append(slot_obs(slot.color, (slot.center_xy_m[0] + 0.05, slot.center_xy_m[1])))
            else:
                rebuilt.append(slot)
        return make_snapshot(tray_slots=rebuilt)

    @pytest.mark.asyncio
    async def test_moved_recheck_places_at_new_baseline(self):
        """目标板移动（10mm，统计显著但低于位置触发阈值——不触发板跟随裁决）：
        携带复核帧经三态闸判 MOVED 放行（板事件已提交/发布分类槽天然新位置），
        放置坐标 = 新基线位置而非旧坐标。"""
        explorer = FakeExplorer(
            frames={
                "placement_check": [self._moved_carry_frame("红", "黄")],
                "carried_recheck": [self._moved_carry_frame("红", "黄")],
            },
            default=self._moved_frame,
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="红", target="黄")

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        # 放置目标 = 发布时间分类槽实体（新基线位置），非抓取前旧坐标
        base = TRAY_COLOR_PRIORS["YELLOW"]
        assert ctx.robot.places[0].x == pytest.approx(base[0] + self._MOVE[0], abs=1e-9)
        assert ctx.robot.places[0].y == pytest.approx(base[1] + self._MOVE[1], abs=1e-9)
        # 三态闸日志：目标侧只采携带单帧（旧 tray_locate 帧退役），一次观察判 MOVED
        moved_logs = [d for _m, action, d in ctx.log_recorder.logs if action == "board_recheck_moved"]
        assert len(moved_logs) >= 1
        assert any("板移动已提交" in d for d in moved_logs)

    @pytest.mark.asyncio
    async def test_inconsistent_keeps_lifted_and_fails(self):
        """目标板证据矛盾（半槽 50mm 移位）：携带复核帧经三态闸判 INCONSISTENT →
        TRAY_POSE_UNCERTAIN（UNRECONSTRUCTABLE）：保持抬升不释放（无 place 命令）、
        不消费旧坐标放置、矛盾帧不进入重试循环（立即失败收口）。"""
        explorer = FakeExplorer(
            frames={"carried_recheck": [self._inconsistent_frame()]},
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="红", target="黄")

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason is BoardAbortReason.UNRECONSTRUCTABLE
        assert "pick" in ctx.robot.calls  # 已抓取
        assert "place" not in ctx.robot.calls  # 保持抬升不释放（放置调用未发生）
        assert any(action == "board_recheck_inconsistent" for _m, action, _d in ctx.log_recorder.logs)
        # 矛盾帧立即失败：不按携带确认次数重试同一矛盾帧
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == 1
        assert "placement_check" not in [call[0] for call in explorer.observe_calls]

    @pytest.mark.asyncio
    async def test_occluded_slot_selects_propagated_and_places(self):
        """全槽遮挡但可靠固连锚点在场：目标色槽帧内无任何直接观测（被遮挡），
        发布分类其槽 = propagated（无容差板先拟合传播到新位姿）→ 择主取
        propagated 槽放置成功（遮挡不等于空槽）+ 板移动放行。#1398 起该场景在
        目标侧携带单帧消费。"""
        explorer = FakeExplorer(
            frames={
                # 携带帧 = 遮挡帧 + 目标侧可见被携带块（落新黄槽位，物理一致）
                "carried_recheck": [
                    make_snapshot(
                        tray_slots=self._occluded_frame().tray_slots
                        + (
                            slot_obs(
                                "RED",
                                (
                                    TRAY_COLOR_PRIORS["YELLOW"][0] + self._MOVE[0],
                                    TRAY_COLOR_PRIORS["YELLOW"][1] + self._MOVE[1],
                                ),
                            ),
                        )
                    )
                ],
                "placement_check": [self._moved_carry_frame("红", "黄")],
            },
            default=self._occluded_frame,
            source_blocks=("RED",),
        )
        ctx = _env(explorer)
        result = await _execute(ctx, explorer, block="红", target="黄")

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        base = TRAY_COLOR_PRIORS["YELLOW"]
        # 放置目标 = propagated 槽新位置（其余 5 槽 direct 锚点拟合传播）
        assert ctx.robot.places[0].x == pytest.approx(base[0] + self._MOVE[0], abs=1e-6)
        assert ctx.robot.places[0].y == pytest.approx(base[1] + self._MOVE[1], abs=1e-6)

    @pytest.mark.asyncio
    async def test_support_recheck_inconsistent_fails_target_unresolved(self):
        """叠放承载复核（目标侧携带单帧）板状态矛盾：承载位置不可信 → 不叠放
        （TARGET_UNRESOLVED），已抓取但未放置（保持抬升不释放、不消费旧坐标）。"""
        explorer = FakeExplorer(
            frames={"carried_recheck": [self._inconsistent_frame()]},
            source_blocks=("YELLOW",),
        )
        ctx = _env(explorer)
        # 预置橙块已确认落槽（承载前置闸），经公开接口与生产同构
        ctx.workspace.register_instance_color("SUPPORT_ORANGE", to_en("橙"))
        ctx.workspace.record_block_on_slot(
            instance_id="SUPPORT_ORANGE",
            slot_id=WorkspaceObject.tray("橙").constellation_key,
            reason="placement_action",
        )
        result = await _execute(ctx, explorer, block="黄", target="橙", target_kind="block")

        assert result.failure is AssemblyStepFailure.TARGET_UNRESOLVED
        assert "pick" in ctx.robot.calls  # 源区定位 + 抓取先完成（#1398 新顺序）
        assert "place" not in ctx.robot.calls
        assert any(action == "board_recheck_inconsistent" for _m, action, _d in ctx.log_recorder.logs)
        assert any(action == "carried_recheck_failed" and "不放置" in d for _m, action, d in ctx.log_recorder.logs)
