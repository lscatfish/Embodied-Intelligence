# SPDX-License-Identifier: Apache-2.0
"""拍摄路径换序（issue #188）：单步循环"先托盘后物块" + 已在观察位则跳过 goto。

换序动机：复测后臂停在 target 侧，旧序下一步长途回 source 拍照再去 target，每步多一次
target↔source 往返。新序：原地拍托盘（已在观察位跳过 goto）→ 去物块区拍块 → 原地抓取 →
放置 → 复测。失败播报顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。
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
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.service import VisionSelectionResult
from robot_protocol.colors import to_zh
from robot_protocol.pose import RobotPose

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import RecordingRobot, StepEnv, VmHeightSeam, make_cancel, make_executor  # noqa: E402
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    SOURCE_POSE,
    TARGET_POSE,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
    goto,
)


class RecordingVision(VmHeightSeam):
    """记录定位顺序的视觉 mock：颜色回显查询色，可注入"找不到"场景。

    高度 seam（VM 后端无存档语义）混入 VmHeightSeam（issue #637）。
    """

    def __init__(self, *, block_found=True, tray_found=True, placed_ok=True):
        self._block_found = block_found
        self._tray_found = tray_found
        self._placed_ok = placed_ok
        self.calls: list[str] = []

    async def find_tray_detailed(self, color, pose, *, waypoint, **_kwargs):
        self.calls.append("find_tray")
        tray = (
            TrayObject(x=0.31, y=0.43, z=0.10, angle=0.0, color=to_zh(color), capture_pose=TARGET_POSE)
            if self._tray_found
            else None
        )
        return VisionSelectionResult(selected=tray, candidates=[], selection_reason="mock")

    async def find_block_detailed(self, color, pose, *, waypoint, **_kwargs):
        self.calls.append("find_block")
        block = (
            BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color=to_zh(color), capture_pose=SOURCE_POSE)
            if self._block_found
            else None
        )
        return VisionSelectionResult(selected=block, candidates=[], selection_reason="mock")

    async def confirm_placed(self, color, pose, *, waypoint, **_kwargs):
        self.calls.append("confirm")
        return self._placed_ok

    def base_position(self, obj):
        return (obj.x, obj.y)


def make_ctx(*, robot_pose=AWAY_POSE, block_found=True, tray_found=True, placed_ok=True):
    robot = RecordingRobot(pose=robot_pose)
    vision = RecordingVision(block_found=block_found, tray_found=tray_found, placed_ok=placed_ok)
    return StepEnv(robot, vision)


def make_motion(ctx) -> Task2Motion:
    snapshot = MotionConfigurationSnapshot(
        revision=1,
        assignments={action.id: action.default_profile for action in ACTION_CATALOG},
        confirmations=(),
    )
    return Task2Motion(ctx.robot, snapshot)


class TestStepOrder:
    """换序后的单步业务顺序（issue #188）。"""

    @pytest.mark.asyncio
    async def test_tray_located_before_block(self):
        """新顺序：拍托盘 → 拍物块 → 抓 → 放 → 复测（远离观察位起始，无跳过）。"""
        ctx = make_ctx()
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        # goto 点位名锁 Task2Motion 运动流硬编码的航点表名（WAYPOINT_*，无常量可导）
        assert ctx.robot.calls == [
            goto(WAYPOINT_TARGET_OBS),
            goto(WAYPOINT_SOURCE_OBS),
            "pick",
            "place",
            goto(WAYPOINT_TARGET_OBS),  # 复测
        ]
        assert ctx.vision.calls == ["find_tray", "find_block", "confirm"]
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}

    @pytest.mark.asyncio
    async def test_skip_target_goto_when_already_there(self):
        """臂已在 target 观察位（复测后原地）：下一步托盘拍照跳过 goto。"""
        ctx = make_ctx(robot_pose=TARGET_POSE)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        assert ctx.robot.calls == [goto(WAYPOINT_SOURCE_OBS), "pick", "place", goto(WAYPOINT_TARGET_OBS)]
        assert len(ctx.log_recorder.skip_logs()) == 1

    @pytest.mark.asyncio
    async def test_consecutive_steps_skip_repeat_target_goto(self):
        """连续两步：第一步复测后臂在 target 侧，第二步不再长途往返 target。"""
        ctx = make_ctx()
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)
        motion = make_motion(ctx)

        first = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=motion
        )
        assert first.failure is None
        ctx.robot.calls.clear()

        second = await executor.execute(
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="紫"), motion=motion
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
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.robot.calls == [goto(WAYPOINT_TARGET_OBS)]
        assert ctx.log_recorder.skip_logs() == []

    @pytest.mark.asyncio
    async def test_skip_within_tolerance(self):
        """在观察位容差内（<2cm）跳过 goto。"""
        near = RobotPose(x=TARGET_POSE.x + OBS_SKIP_TOLERANCE_M - 0.01, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
        ctx = make_ctx(robot_pose=near, tray_found=False)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.robot.calls == []
        assert len(ctx.log_recorder.skip_logs()) == 1

    @pytest.mark.asyncio
    async def test_missing_waypoint_still_falls_back_go_home(self):
        """点位未示教：跳过判定不适用，维持既有 go_home 回退。"""
        ctx = make_ctx(tray_found=False)
        ctx.robot._waypoints = {}  # 替身私有属性，非生产 `._`，#685 豁免登记（RecordingRobot 无点位）
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert "go_home" in ctx.robot.calls


class TestFailureOrder:
    """失败播报顺序变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND（先拍托盘）。"""

    @pytest.mark.asyncio
    async def test_tray_not_found_short_circuits_before_block_visit(self):
        """托盘找不到：不去物块区、不定位方块，直接 TRAY_NOT_FOUND。"""
        ctx = make_ctx(tray_found=False, block_found=False)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert ctx.vision.calls == ["find_tray"]  # 方块定位未发生
        assert goto(WAYPOINT_SOURCE_OBS) not in ctx.robot.calls
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_block_not_found_after_tray_located(self):
        """托盘找到而方块缺失：BLOCK_NOT_FOUND，托盘选择结果保留在业务结果里。"""
        ctx = make_ctx(block_found=False)
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.BLOCK_NOT_FOUND
        assert result.tray_selection is not None and result.tray_selection.selected is not None
        assert result.block_selection is not None and result.block_selection.selected is None
        assert ctx.vision.calls == ["find_tray", "find_block"]
        assert "pick" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_runner_speaks_tray_failure_first(self):
        """任务层播报：两者都缺时先播"托盘识别失败"而非"方块缺失"。"""
        ctx = make_ctx(tray_found=False, block_found=False)
        runner = AssemblyTaskRunner(ctx, make_cancel())

        outcome = await runner.execute_one(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            total=1,
            motion=make_motion(ctx),
        )

        assert outcome.status == "skipped"
        await ctx.announcer.wait_idle()  # 步首预告与失败句经 Announcer 异步串行播出
        assert any("托盘识别失败" in s for s in ctx.speech.spoken)
        assert not any("方块缺失" in s for s in ctx.speech.spoken)
