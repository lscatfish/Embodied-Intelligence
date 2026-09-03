# SPDX-License-Identifier: Apache-2.0
"""拍摄路径换序（issue #188）：单步循环"先托盘后物块" + 已在观察位则跳过 goto。

换序动机：复检后臂停在 target 侧，旧序下一步长途回 source 拍照再去 target，每步多一次
target↔source 往返。新序：原地拍托盘（已在观察位跳过 goto）→ 去物块区拍块 → 原地抓取 →
放置 → 复测。失败播报顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。

#1333 W3b v2 + #1331 W6：槽侧定位与复检采帧走 explorer（FakeExplorer 脚本帧），
# 顺序断言以 explorer.observe_calls 的 stage 序与 robot.calls 的 goto 序为准。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.step import (
    OBS_SKIP_TOLERANCE_M,
    AssemblyStepFailure,
)
from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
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
    make_cancel,
    make_executor,
    make_snapshot,
    recheck_frame,
    slot_priors,
)
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    TARGET_POSE,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
    goto,
    tray_baseline_snapshot,
)


class RecordingVision(VmHeightSeam):
    """高度组装 seam 的最小视觉替身：抓放目标组装委托生产纯函数。

    槽侧定位/复检采帧已走 explorer（#1333 W3b v2），本替身不再承担检测 I/O；
    槽底接触高度固定 0.06（生产 slot_floor_touch_z 存档口径）。
    """

    def slot_floor_touch_z(self):
        return 0.06


def make_ctx(
    *,
    robot_pose=AWAY_POSE,
    tray_found=True,
    explorer=None,
):
    robot = RecordingRobot(pose=robot_pose)
    vision = RecordingVision()
    # tray_locate 帧脚本：找不到托盘 = 空帧（无槽观测）；缺省六槽直接观测帧
    frames = None if tray_found else {"tray_locate": [make_snapshot()]}
    ctx = StepEnv(robot, vision, explorer=explorer or FakeExplorer(frames=frames))
    # bootstrap 先行（生产由 runner.start() 的 explorer.discover 建基线，#1333 v2）：
    # 单步执行前托盘基线必须已建，测试经公开接口等价预置
    ctx.workspace.record_tray_baseline(tray_baseline_snapshot(slot_priors()))
    return ctx


def make_motion(ctx) -> Task2Motion:
    snapshot = MotionConfigurationSnapshot(
        revision=1,
        assignments={action.id: action.default_profile for action in ACTION_CATALOG},
        confirmations=(),
    )
    return Task2Motion(ctx.robot, snapshot)


_SESSION = "order-test"


class TestStepOrder:
    """换序后的单步业务顺序（issue #188）。"""

    @pytest.mark.asyncio
    async def test_tray_located_before_block(self):
        """新顺序：拍托盘 → 拍物块 → 抓 → 放 → 复测（远离观察位起始，无跳过）。"""
        # 复检帧：红块已落在黄槽（六槽观测 + 黄槽位置红候选 → 复检档 1 确认）
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]})
        ctx = make_ctx(explorer=explorer)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is None
        assert result.confirmation.name == "CONFIRMED"
        # goto 点位名锁 Task2Motion 运动流硬编码的航点表名（WAYPOINT_*，无常量可导）
        assert ctx.robot.calls == [
            goto(WAYPOINT_TARGET_OBS),
            goto(WAYPOINT_SOURCE_OBS),
            "pick",
            "place",
            goto(WAYPOINT_TARGET_OBS),  # 复测
        ]
        # 采帧序：槽侧定位 → 复检（块测量走多目，不经 explorer）
        assert [call[0] for call in ctx.explorer.observe_calls] == ["tray_locate", "placement_check"]
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}

    @pytest.mark.asyncio
    async def test_skip_target_goto_when_already_there(self):
        """臂已在 target 观察位（复测后原地）：下一步托盘拍照跳过 goto。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]})
        ctx = make_ctx(robot_pose=TARGET_POSE, explorer=explorer)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is None
        assert ctx.robot.calls == [goto(WAYPOINT_SOURCE_OBS), "pick", "place", goto(WAYPOINT_TARGET_OBS)]
        assert len(ctx.log_recorder.skip_logs()) == 1

    @pytest.mark.asyncio
    async def test_consecutive_steps_skip_repeat_target_goto(self):
        """连续两步：第一步复测后臂在 target 侧，第二步不再长途往返 target。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄"), recheck_frame("绿", "紫")]})
        ctx = make_ctx(explorer=explorer)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)
        motion = make_motion(ctx)

        first = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=motion,
            session_id=_SESSION,
        )
        assert first.failure is None
        ctx.robot.calls.clear()

        second = await executor.execute(
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="紫"),
            motion=motion,
            session_id=_SESSION,
        )

        assert second.failure is None
        assert ctx.robot.calls == [goto(WAYPOINT_SOURCE_OBS), "pick", "place", goto(WAYPOINT_TARGET_OBS)]
        assert len(ctx.log_recorder.skip_logs()) == 1
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄", "紫"}

    @pytest.mark.asyncio
    async def test_no_skip_when_pose_outside_tolerance(self):
        """在观察位容差外（>2cm）不跳过：正常 goto。"""
        near = RobotPose(x=TARGET_POSE.x + OBS_SKIP_TOLERANCE_M + 0.01, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.robot.calls == [goto(WAYPOINT_TARGET_OBS)]
        assert ctx.log_recorder.skip_logs() == []

    @pytest.mark.asyncio
    async def test_skip_within_tolerance(self):
        """在观察位容差内（<2cm）跳过 goto。"""
        near = RobotPose(x=TARGET_POSE.x + OBS_SKIP_TOLERANCE_M - 0.01, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.robot.calls == []
        assert len(ctx.log_recorder.skip_logs()) == 1

    @pytest.mark.asyncio
    async def test_missing_waypoint_still_falls_back_go_home(self):
        """点位未示教：跳过判定不适用，维持既有 go_home 回退。"""
        ctx = make_ctx(tray_found=False)
        ctx.robot._waypoints = {}  # 替身私有属性，非生产 `._`，#685 豁免登记（RecordingRobot 无点位）
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert "go_home" in ctx.robot.calls


class TestFailureOrder:
    """失败播报顺序变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND（先拍托盘）。"""

    @pytest.mark.asyncio
    async def test_tray_not_found_short_circuits_before_block_visit(self):
        """托盘找不到：不去物块区、不定位方块，直接 TRAY_NOT_FOUND。"""
        ctx = make_ctx(tray_found=False)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert [call[0] for call in ctx.explorer.observe_calls] == ["tray_locate"]  # 复检未发生
        assert goto(WAYPOINT_SOURCE_OBS) not in ctx.robot.calls
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_height_unresolved_after_tray_located(self):
        """托盘找到而块高度测量失败：HEIGHT_UNRESOLVED（多目质量闸未过）。"""
        ctx = make_ctx()
        executor = make_executor(
            ctx.robot,
            ctx.vision,
            ctx.workspace,
            ctx.log,
            explorer=ctx.explorer,
            multiview=FakeMultiview(status="unresolved"),
        )

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is AssemblyStepFailure.HEIGHT_UNRESOLVED
        assert [call[0] for call in ctx.explorer.observe_calls] == ["tray_locate"]
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_runner_speaks_tray_failure_first(self):
        """任务层播报：两者都缺时先播"托盘识别失败"而非"方块缺失"。"""
        ctx = make_ctx(tray_found=False)
        runner = AssemblyTaskRunner(ctx, make_cancel(), explorer=ctx.explorer)

        ok = await runner.execute_one(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            total=1,
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert ok is False
        await ctx.announcer.wait_idle()  # 步首预告与失败句经 Announcer 异步串行播出
        assert any("托盘识别失败" in s for s in ctx.speech.spoken)
        assert not any("方块缺失" in s for s in ctx.speech.spoken)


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

    @pytest.mark.asyncio
    async def test_recheck_is_single_frame_no_height_remeasure(self):
        """放置前托盘复核（tray_locate + 复检）为单帧板状态检查：多目测量只发生
        在抓取前的块测量（恰好一次），复检不复测方块高度。"""
        explorer = FakeExplorer(frames={"placement_check": [recheck_frame("红", "黄")]})
        ctx = make_ctx(explorer=explorer)
        executor = make_executor(
            ctx.robot, ctx.vision, ctx.workspace, ctx.log, explorer=ctx.explorer, multiview=ctx.multiview
        )

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert result.failure is None
        assert result.confirmation.name == "CONFIRMED"
        # 单帧板状态检查：tray_locate 与复检各一帧，多目块测量恰好一次（抓取前）
        assert [call[0] for call in ctx.explorer.observe_calls] == ["tray_locate", "placement_check"]
        assert [call[0] for call in ctx.explorer.capture_calls] == []
        assert ctx.multiview.calls == ["红"]
