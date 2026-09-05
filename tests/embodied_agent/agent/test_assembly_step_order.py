# SPDX-License-Identifier: Apache-2.0
"""#1398 新状态机顺序（issue #1335 决议）与高度快照链路（issue #1340 H5/#1362）。

统一状态机：``SOURCE_LOCATE → HEIGHT_RESOLVE → PICK → TARGET_CARRY_OBSERVE →
CARRY_CONFIRM + BOARD_RECHECK/SUPPORT_RECHECK → PLACE → RELATION_COMMIT → VERIFY``。

- 源区定位先于抓取（每步抓取前在源区拍一帧，旧「先拍目标托盘 → 再源区抓块 →
  复用旧目标坐标放置」流程已随 #1398 退役）；
- 抓取后才到目标侧，且目标侧只去独立 ``target_carry_obs`` 持块观察位（不默认复用
  空载 target_area_obs）；到位只拍一帧同帧确认携带 + 板/承载，不默认双拍；
- 目标侧处理完成前机械臂保持安全持块姿态，禁止下降释放（place 只发生在携带确认后）。

#1333 W3b v2 + #1331 W6：槽侧定位与复检采帧走 explorer（FakeExplorer 脚本帧），
顺序断言以 explorer.observe_calls 的 stage 序与 robot.calls 的 goto 序为准。

#1340 H5/#1362 高度链路：逐步默认多目测高已退役——步骤高度来自步级冻结快照；
普通步骤（已建档）零多目调用，缺档才 Builder 补测并作为本步前置数据消费。
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from embodied_agent.agent.height.models import HeightSourceMode
from embodied_agent.agent.tasks.assembly.step import (
    OBS_SKIP_TOLERANCE_M,
    AssemblyStepFailure,
)
from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.agent.workspace import STEP_MAX_FAILURES
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot
from embodied_agent.motion.flows.task2 import Task2Motion
from robot_protocol.pose import RobotPose

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    FakeExplorer,
    FakeMultiview,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    carried_tray_frame,
    make_cancel,
    make_executor,
    make_snapshot,
    recheck_frame,
    slot_priors,
)
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    SOURCE_POSE,
    WAYPOINT_CARRY_OBS,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
    goto,
    tray_baseline_submission,
)


class RecordingVision(VmHeightSeam):
    """高度组装 seam 的最小视觉替身：抓放目标组装委托生产纯函数。

    槽侧定位/复检采帧已走 explorer（#1333 W3b v2），本替身不再承担检测 I/O；
    台面接触高度缺省 0.0（VmHeightSeam #1362 口径）、槽底接触高度固定 0.06
    （生产 slot_floor_touch_z 存档口径）。
    """

    def slot_floor_touch_z(self):
        return 0.06


class _PickFailureRobot(RecordingRobot):
    """pick_block 机械动作失败注入（#1398 PICK_ACTION_FAILED 三态：返回 False /
    抛错两态，均不等价携带成功）。"""

    def __init__(self, *, raise_error: bool = False):
        super().__init__()
        self._raise_error = raise_error

    async def pick_at(self, target, speeds=None):
        self.calls.append("pick")
        if self._raise_error:
            raise RuntimeError("模拟抓取动作失败")
        return False


def make_ctx(
    *,
    robot_pose=AWAY_POSE,
    tray_found=True,
    explorer=None,
    source_blocks=("RED",),
    multiview=None,
    robot=None,
):
    robot = robot if robot is not None else RecordingRobot(pose=robot_pose)
    vision = RecordingVision()
    # 目标侧携带帧脚本：找不到托盘 = 空帧（无槽观测，板状态不可信）；缺省六槽
    # 直接观测帧；source_blocks：源区独立块色集（block_area 侧观察帧自动追加候选）
    frames = None if tray_found else {"carried_recheck": [make_snapshot()]}
    ctx = StepEnv(
        robot,
        vision,
        explorer=explorer or FakeExplorer(frames=frames, source_blocks=source_blocks),
        multiview=multiview,
    )
    # bootstrap 先行（生产由 runner.start() 的 explorer.bootstrap_tray 建基线，#1339 W2）：
    # 单步执行前托盘基线必须已建，测试经公开接口等价预置
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    return ctx


def make_motion(ctx) -> Task2Motion:
    snapshot = MotionConfigurationSnapshot(
        revision=1,
        assignments={action.id: action.default_profile for action in ACTION_CATALOG},
        confirmations=(),
    )
    return Task2Motion(ctx.robot, snapshot)


_SESSION = "order-test"


def tray_carried_frames(steps: Sequence[tuple[str, str]]) -> dict:
    """入槽单步帧脚本（#1338 §6 tray 路径）：每步复检档 1 + 携带复核确认被携带
    块可见（目标侧照片 CARRIED_CONFIRMED 才允许释放）。"""
    return {
        "placement_check": [recheck_frame(b, t) for b, t in steps],
        "carried_recheck": [carried_tray_frame(b, t) for b, t in steps],
    }


def make_step_executor(ctx, **overrides):
    """统一装配 executor：显式共享 StepEnv 的高度栈（service + builder 与
    explorer 同源，补测消费定位发布的同一快照链路）。"""
    return make_executor(
        ctx.robot,
        ctx.vision,
        ctx.workspace,
        ctx.log,
        explorer=ctx.explorer,
        heights=ctx.heights,
        height_builder=ctx.height_builder,
        **overrides,
    )


def ensure_height_session(ctx) -> None:
    """幂等开启高度会话：多步直调共用同一会话（生产 start_session 一次/局）。

    ``snapshot`` 只在无会话时抛 RuntimeError（service._require_session 唯一
    抛错路径），以此判定是否需要开启。
    """
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)


async def catalog_blocks(ctx, *, colors=("RED",)) -> None:
    """开局建档等价预置（生产由 runner.start() 的 builder.build 执行）。

    走真实 Builder.survey → 逐实例多目测量 → service 登记；此后步骤快照
    命中档案，普通步骤零多目调用（#1362 验收口径）。
    """
    ensure_height_session(ctx)
    await ctx.height_builder.build(session_id=_SESSION, motion=make_motion(ctx))


async def execute_with_step(ctx, executor, task, *, cataloged=False):
    """以生产口径执行一步：begin_step 冻结快照 → execute → end_step。

    未建档（cataloged=False）时快照为空记录，步骤内走缺档补测路径——与
    runner 直调 execute_one 的行为一致（生产恒在 start() 内先建档）。
    """
    if not cataloged:
        ensure_height_session(ctx)
    snapshot = ctx.heights.begin_step(session_id=_SESSION, step=task.seq)
    try:
        return await executor.execute(task, motion=make_motion(ctx), session_id=_SESSION, height_snapshot=snapshot)
    finally:
        ctx.heights.end_step(session_id=_SESSION, step=task.seq)


class TestStepOrder:
    """#1398 新状态机顺序（源区定位先于抓取、抓取后才到目标侧、目标侧单帧后才放置）。"""

    @pytest.mark.asyncio
    async def test_source_located_before_pick_then_carry_observation(self):
        """全序：源区定位 → 抓取 → 目标侧持块观察（独立 target_carry_obs）→ 放置 →
        复检；抓取前无任何目标区观察位移动（旧「先拍托盘再抓块」退役）。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is None
        assert result.confirmation.name == "CONFIRMED"
        # 源区定位先于抓取；目标侧只去独立持块观察位（target_carry_obs），不复用
        # 空载 target_area_obs 做抓取前预定位；放置后复检回空载目标观察位
        assert ctx.robot.calls == [
            goto(WAYPOINT_SOURCE_OBS),
            "pick",
            goto(WAYPOINT_CARRY_OBS),
            "place",
            goto(WAYPOINT_TARGET_OBS),
        ]
        # 采帧序：源区定位 → 目标侧携带单帧 → 复检（旧 tray_locate 帧已退役）
        assert [call[0] for call in ctx.explorer.observe_calls] == [
            "block_locate",
            "carried_recheck",
            "placement_check",
        ]
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}

    @pytest.mark.asyncio
    async def test_target_side_visited_only_after_pick(self):
        """目标侧移动只发生在抓取之后（旧「先拍托盘再抓块」退役）：首个 goto 是
        源区，目标区相关 goto 全在 pick 之后。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is None
        pick_index = ctx.robot.calls.index("pick")
        assert ctx.robot.calls.index(goto(WAYPOINT_SOURCE_OBS)) < pick_index
        for name in (WAYPOINT_CARRY_OBS, WAYPOINT_TARGET_OBS):
            if goto(name) in ctx.robot.calls:
                assert ctx.robot.calls.index(goto(name)) > pick_index

    @pytest.mark.asyncio
    async def test_carry_observation_single_frame_before_place(self):
        """目标侧持块观察单帧（正常路径不默认双拍）：carried_recheck 恰一帧，
        pick 先于 place（携带确认完成前无下降/释放调用）。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is None
        carried_checks = [call for call in ctx.explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == 1
        assert ctx.robot.calls.index("pick") < ctx.robot.calls.index("place")

    @pytest.mark.asyncio
    async def test_skip_source_goto_when_already_at_source(self):
        """臂已在源区观察位：源区定位跳过 goto（每步抓取前源区单帧定位不变）。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(robot_pose=SOURCE_POSE, explorer=explorer)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is None
        assert ctx.robot.calls == [
            "pick",
            goto(WAYPOINT_CARRY_OBS),
            "place",
            goto(WAYPOINT_TARGET_OBS),
        ]
        assert len(ctx.log_recorder.skip_logs()) == 1  # 源区定位跳过

    @pytest.mark.asyncio
    async def test_no_skip_when_pose_outside_tolerance(self):
        """在观察位容差外（>2cm）不跳过：正常 goto。"""
        near = RobotPose(x=SOURCE_POSE.x + OBS_SKIP_TOLERANCE_M + 0.01, y=SOURCE_POSE.y, z=SOURCE_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        # 源区定位正常 goto；携带帧空帧（零候选）经 W6 三态闸判「无拟合 = 板状态
        # 不可信」→ 已抓取、TRAY_POSE_UNCERTAIN 保持抬升不放置；收口统一进恢复链
        # （终审 Spec P2-1，回溯回源区：恢复帧源区红块在原位 = 明确掉落不释放）
        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert ctx.robot.calls == [
            goto(WAYPOINT_SOURCE_OBS),
            "pick",
            goto(WAYPOINT_CARRY_OBS),
            goto(WAYPOINT_SOURCE_OBS),
        ]
        assert ctx.log_recorder.skip_logs() == []

    @pytest.mark.asyncio
    async def test_skip_within_tolerance(self):
        """在观察位容差内（<2cm）跳过 goto。"""
        near = RobotPose(x=SOURCE_POSE.x + OBS_SKIP_TOLERANCE_M - 0.01, y=SOURCE_POSE.y, z=SOURCE_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        # 源区定位跳过 + 恢复链回源区：携带期间已 goto 到持块观察位（位姿离开
        # 源区），恢复链回源区不再处于容差内 → 恢复帧明确掉落不释放
        assert ctx.robot.calls == ["pick", goto(WAYPOINT_CARRY_OBS), goto(WAYPOINT_SOURCE_OBS)]
        assert len(ctx.log_recorder.skip_logs()) == 1  # 源区定位跳过

    @pytest.mark.asyncio
    async def test_missing_waypoint_still_falls_back_go_home(self):
        """点位未示教：跳过判定不适用，维持既有 go_home 回退；持块观察位未示教
        按失败次数换候选后仍无可用点 → CARRIED_UNCONFIRMED 收口。"""
        ctx = make_ctx(tray_found=False)
        ctx.robot._waypoints = {}  # 替身私有属性，非生产 `._`，#685 豁免登记（RecordingRobot 无点位）
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        assert "go_home" in ctx.robot.calls  # 源区定位缺航点回退


class TestFailureOrder:
    """#1398 失败顺序：源区定位/高度/抓取失败先于目标侧访问（旧「先拍托盘」退役）。"""

    @pytest.mark.asyncio
    async def test_block_not_found_short_circuits_before_pick(self):
        """源区零候选（空帧）：BLOCK_NOT_FOUND，不去目标侧、不抓不放。"""
        ctx = make_ctx(source_blocks=())
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.BLOCK_NOT_FOUND
        assert [call[0] for call in ctx.explorer.observe_calls] == ["block_locate"]  # 目标侧/复检未发生
        assert goto(WAYPOINT_CARRY_OBS) not in ctx.robot.calls
        assert "pick" not in ctx.robot.calls
        assert "place" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_height_unresolved_after_source_located(self):
        """源块定位成功而高度补测失败：HEIGHT_UNRESOLVED（多目质量闸未过，不兜底），
        不抓不放。"""
        ctx = make_ctx(multiview=FakeMultiview(status="unresolved"))
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.HEIGHT_UNRESOLVED
        assert [call[0] for call in ctx.explorer.observe_calls] == ["block_locate"]
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_source_unavailable_when_multiple_candidates(self):
        """同色多候选（#1338 §五.3：同色候选无法唯一关联不随意选取）：源块单帧
        定位到两个同色实例 → SOURCE_UNAVAILABLE，不抓不放。"""
        ctx = make_ctx(source_blocks=("RED", "RED"))  # 源区两个同色红块（横向步距 50mm）
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.SOURCE_UNAVAILABLE
        assert [call[0] for call in ctx.explorer.observe_calls] == ["block_locate"]
        assert "pick" not in ctx.robot.calls
        assert "place" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_tray_inconsistent_fails_after_pick_keeps_lifted(self):
        """目标板证据矛盾（携带帧空帧 = 无拟合）：源区定位 + 抓取先完成，目标侧
        携带帧经 W6 三态闸判板状态不可信 → TRAY_POSE_UNCERTAIN：保持抬升不释放
        （无 place 命令）、不消费旧坐标放置。"""
        ctx = make_ctx(tray_found=False)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert "pick" in ctx.robot.calls  # 已抓取
        assert "place" not in ctx.robot.calls  # 保持抬升不释放
        assert any(action == "board_recheck_inconsistent" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_runner_speaks_block_missing_first(self):
        """任务层播报：源区缺块先播"方块缺失"（旧「先拍托盘」先播托盘失败已退役）。"""
        ctx = make_ctx(tray_found=False, source_blocks=())
        runner = AssemblyTaskRunner(
            ctx, make_cancel(), explorer=ctx.explorer, heights=ctx.heights, height_builder=ctx.height_builder
        )
        ensure_height_session(ctx)

        ok = await runner.execute_one(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            total=1,
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert ok is False
        await ctx.announcer.wait_idle()  # 步首预告与失败句经 Announcer 异步串行播出
        assert any("方块缺失" in s for s in ctx.speech.spoken)
        assert not any("位姿不可重建" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_tray_carried_unconfirmed_keeps_lifted_and_fails_by_count(self):
        """入槽路径携带确认（#1338 §6 tray 路径）：目标侧照片看不到被携带块 →
        CARRIED_UNCONFIRMED——保持抬升不释放（无 place 命令），按失败次数（非
        wall-clock 超时）进入恢复（#1399：回源区恢复观察发现块已掉落回原位 =
        明确掉落 → 不释放），复核上限后该步明确失败（tray/block 同闸）。"""
        explorer = FakeExplorer(source_blocks=("RED",))  # 缺省帧无被携带块候选
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        # 抬升不释放：抓取了但未放置（无 place 命令）
        assert "pick" in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        # 复核恰好 STEP_MAX_FAILURES 次（失败次数上限语义，非超时）
        carried_checks = [call for call in ctx.explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == STEP_MAX_FAILURES
        assert any(action == "carried_unconfirmed" for _m, action, _d in ctx.log_recorder.logs)
        # 恢复链接入（#1399）：回源区恢复观察帧显示红块在原位 → 明确掉落不释放
        assert result.recovery is not None
        assert result.recovery.kind == "dropped"
        assert any(action == "recovery_dropped" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_pick_action_failed_stops_before_target_side(self):
        """pick_block 返回 False（机械动作序列未完成，#1398 PICK_ACTION_FAILED 三态）：
        不进入目标侧放置链——无持块观察移动、无 place、无目标侧采帧。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer, robot=_PickFailureRobot())
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is AssemblyStepFailure.PICK_ACTION_FAILED
        assert "pick" in ctx.robot.calls  # 机械动作已发起但返回 False
        assert goto(WAYPOINT_CARRY_OBS) not in ctx.robot.calls
        assert goto(WAYPOINT_TARGET_OBS) not in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        assert all(stage != "carried_recheck" for stage, _site, _session, _roles in ctx.explorer.observe_calls)

    @pytest.mark.asyncio
    async def test_pick_raise_propagates_without_target_side(self):
        """pick_block 抛错（机械动作异常）：异常上浮，不进入目标侧放置链。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer, robot=_PickFailureRobot(raise_error=True))
        executor = make_step_executor(ctx)

        with pytest.raises(RuntimeError, match="模拟抓取动作失败"):
            await execute_with_step(
                ctx,
                executor,
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            )

        assert goto(WAYPOINT_CARRY_OBS) not in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        assert all(stage != "carried_recheck" for stage, _site, _session, _roles in ctx.explorer.observe_calls)


class TestHeightSnapshotChain:
    """#1340 H5/#1362 验收：普通步骤零多目、缺档才补测、快照步级冻结。"""

    @pytest.mark.asyncio
    async def test_cataloged_step_makes_no_multiview_call(self):
        """普通步骤不调用多目：开局建档命中快照，块定位/高度/放置全程零多目。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)
        await catalog_blocks(ctx)  # 开局建档恰一次多目（红）
        assert ctx.multiview.calls == ["红"]

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            cataloged=True,
        )

        assert result.failure is None
        assert ctx.multiview.calls == ["红"]  # 步骤执行零多目（快照命中，不重测）
        assert ctx.explorer.survey_calls == [(_SESSION, "block_area", "height_catalog")]

    @pytest.mark.asyncio
    async def test_missing_record_ensures_once_and_consumes_as_step_data(self):
        """缺档才补测：恰一次 ensure_instance，补测结果作为本步前置数据消费
        （抓取 z = 台面基准 + 补测高度），不回写快照。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        )

        assert result.failure is None
        assert ctx.multiview.calls == ["红"]  # 补测恰一次
        assert result.block_selection.instance_id is not None
        # 抓取高度 = 台面基准(0.0) + 补测高度(0.03)；放置高度 = 槽底(0.06) + 0.03
        assert ctx.robot.picks[0].z == pytest.approx(0.03)
        assert ctx.robot.places[0].z == pytest.approx(0.09)

    @pytest.mark.asyncio
    async def test_step_snapshot_frozen_during_step(self):
        """高度快照步级冻结：步骤执行中登记的模式切换不影响本步（仍走
        MULTIVIEW 补测），下一步边界才应用 MANUAL。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)
        ctx.heights.start_session(_SESSION)
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
        assert snapshot.mode is HeightSourceMode.MULTIVIEW

        # 步骤执行中收到"使用人工高度"：只登记 pending，本步快照不切换
        change = ctx.heights.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
        assert change.applied is False

        motion = make_motion(ctx)
        try:
            result = await executor.execute(
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
                motion=motion,
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=1)

        assert result.failure is None  # 本步仍按冻结快照的 MULTIVIEW 补测成功
        assert ctx.multiview.calls == ["红"]
        # 下一步边界应用 pending：新快照为 MANUAL（人工档案未填写 → 明确失败）
        next_snapshot = ctx.heights.begin_step(session_id=_SESSION, step=2)
        try:
            assert next_snapshot.mode is HeightSourceMode.MANUAL
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=2)

    @pytest.mark.asyncio
    async def test_manual_missing_fails_without_multiview_fallback(self):
        """MANUAL 档案未填写该色：明确 HEIGHT_UNRESOLVED，不静默回退多目。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)
        ctx.heights.start_session(_SESSION)  # 人工档案 = 全 null 模板（未填写）
        ctx.heights.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")  # 空闲立即生效
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)

        try:
            result = await executor.execute(
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
                motion=make_motion(ctx),
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=1)

        assert result.failure is AssemblyStepFailure.HEIGHT_UNRESOLVED
        assert ctx.multiview.calls == []  # MANUAL 缺档不调多目兜底


class TestObservationChainConsumption:
    """#1331 W6/#1358 验收：生产路径不再直调 assessment 归类或 raw follower，
    槽侧定位/复检走 observe_at_current 且复检不触发方块高度双目重测。"""

    def test_production_path_no_direct_assessment(self):
        """step.py 不再 import/调用 assessment 归类（classify_scene_candidates/
        candidates_by_color 入口全删），也不引用旧 raw follower resolve_from_observation。"""
        import inspect

        from embodied_agent.agent.tasks.assembly import step as step_module

        source = inspect.getsource(step_module)
        assert "classify_scene_candidates" not in source
        assert "candidates_by_color" not in source
        assert "resolve_from_observation" not in source

    def test_production_path_consumes_published_snapshot_only(self):
        """槽侧定位/复检经 observe_at_current 消费发布快照，不再自行 capture_at_current。"""
        import inspect

        from embodied_agent.agent.tasks.assembly import step as step_module

        source = inspect.getsource(step_module)
        assert "observe_at_current" in source
        assert "capture_at_current(" not in source  # 不再自调用低层采帧入口

    def test_retired_per_step_multiview_path(self):
        """逐步默认多目测高路径已删除：_measure_block/_station_names/_explorer_instance
        方法与 step-temp 临时实例兜底不再存在于生产类（#1362 验收硬项）。"""
        import inspect

        from embodied_agent.agent.tasks.assembly import step as step_module

        executor_cls = step_module.AssemblyStepExecutor
        assert not hasattr(executor_cls, "_measure_block")
        assert not hasattr(executor_cls, "_station_names")
        assert not hasattr(executor_cls, "_explorer_instance")
        assert "step-temp" not in inspect.getsource(step_module)

    def test_retired_pre_pick_target_phase(self):
        """旧「先拍托盘再抓块」流程已退役：#1398 起生产类无 _resolve_support_measurement
        （叠放承载重观测并入携带帧），不再有 support_locate 观察阶段。"""
        import inspect

        from embodied_agent.agent.tasks.assembly import step as step_module

        executor_cls = step_module.AssemblyStepExecutor
        assert not hasattr(executor_cls, "_resolve_support_measurement")
        assert "support_locate" not in inspect.getsource(step_module)

    @pytest.mark.asyncio
    async def test_recheck_is_single_frame_no_height_remeasure(self):
        """目标侧携带复核 + 复检为单帧板状态检查：已建档步骤全程零多目，复检不复测
        方块高度；目标侧只采携带单帧（无 tray_locate 双拍）。"""
        explorer = FakeExplorer(frames=tray_carried_frames([("红", "黄")]), source_blocks=("RED",))
        ctx = make_ctx(explorer=explorer)
        executor = make_step_executor(ctx)
        await catalog_blocks(ctx)
        assert ctx.multiview.calls == ["红"]  # 建档恰一次

        result = await execute_with_step(
            ctx,
            executor,
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            cataloged=True,
        )

        assert result.failure is None
        assert result.confirmation.name == "CONFIRMED"
        # 单帧板状态检查：源区定位/目标侧携带/复检各一帧（旧 tray_locate 帧退役）；
        # 多目零调用
        assert [call[0] for call in ctx.explorer.observe_calls] == [
            "block_locate",
            "carried_recheck",
            "placement_check",
        ]
        assert [call[0] for call in ctx.explorer.capture_calls] == []
        assert ctx.multiview.calls == ["红"]
