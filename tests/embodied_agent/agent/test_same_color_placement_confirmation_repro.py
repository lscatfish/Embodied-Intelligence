# SPDX-License-Identifier: Apache-2.0
"""同色方块压同色托盘后的放置确认回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot
from embodied_agent.motion.flows.task2 import Task2Motion
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.models import ColorCandidate, VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.service import VisionService
from robot_protocol.colors import ZH_TO_EN, to_zh
from robot_protocol.pose import RobotPose

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import StepEnv, make_cancel  # noqa: E402
from testkit_data import WAYPOINT_SOURCE_OBS  # noqa: E402


class _PlacementBackend(OpenCVDetectBackend):
    """模拟源区方块、目标托盘和放置后的落槽测量结果（#1333 复检测量口径）。

    target_visible_after_placement=False（旧「托盘色消失」）→ 复检块出现在预期
    槽位（成功）；True（旧「托盘色仍可见」）→ 复检块出现在别处（误放失败）。
    """

    def __init__(self, *, target_visible_after_placement: bool):
        self._target_visible_after_placement = target_visible_after_placement

    async def detect_with_evidence(self, color, waypoint, capture_pose, *, plane=None):
        if waypoint == WAYPOINT_SOURCE_OBS:
            objects = [VisionObject(x=0.1, y=0.2, z=0.0, angle=0.0)]
        else:
            objects = [VisionObject(x=0.3, y=0.4, z=0.0, angle=0.0)]
        return OpenCVDetectionBatch(
            objects=objects, detections=[], image_path="/fake/placement.jpg", plane=plane, capture_pose=capture_pose
        )

    async def detect_colors(self, colors, waypoint, capture_pose, *, plane=None):
        # 落槽测量（块色）：在/不在预期槽位由替身开关决定
        if self._target_visible_after_placement:
            measured = [VisionObject(x=0.36, y=0.4, z=0.0, angle=0.0)]  # 60mm 外（误放）
        else:
            measured = [VisionObject(x=0.3, y=0.4, z=0.0, angle=0.0)]  # 预期槽位上
        return {
            color: OpenCVDetectionBatch(
                objects=measured,
                detections=[
                    ColorCandidate(
                        color=color, center_px=(0.0, 0.0), corners_px=(), area_px=1.0, angle_deg=None, quality=None
                    )
                ]
                * len(measured),
                image_path="/fake/recheck.jpg",
                plane=plane,
            )
            for color in colors
        }


class _Vm:
    @property
    def is_connected(self):
        return True


class _Robot:
    def __init__(self, *, fail_place: bool = False):
        self._fail_place = fail_place

    def waypoint_pose(self, name):
        return None  # 无点位表：跳过判定不适用，维持 goto 语义（issue #188 接口）

    async def goto_waypoint(self, waypoint, speed_gear=None):
        pass

    async def light(self, enabled):
        pass

    async def get_pose(self):
        return RobotPose(x=0.0, y=0.0, z=0.2, qw=1.0)

    async def pick_at(self, target, speeds=None):
        pass

    async def place_at(self, target, speeds=None, *, tray_key=None):
        if self._fail_place:
            raise RuntimeError("模拟放置失败")

    async def go_home(self, speed_gear=None):
        pass


class _Gui:
    """GuiProtocol fake（issue #393）：TaskActivity 事件留痕。"""

    def __init__(self):
        self.activities: list[TaskActivity] = []

    def push_activity(self, activity):
        self.activities.append(activity)


def _env(backend, *, robot=None, gui=None) -> StepEnv:
    vm = _Vm()
    return StepEnv(robot or _Robot(), VisionService(vm, backend, frame_source=VmFrameSource(vm)), gui=gui)


def _motion(ctx) -> Task2Motion:
    return Task2Motion(
        ctx.robot,
        MotionConfigurationSnapshot(
            revision=1,
            assignments={action.id: action.default_profile for action in ACTION_CATALOG},
            confirmations=(),
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("block_color,target_color", [(color, color) for color in ZH_TO_EN] + [("RED", "RED")])
@pytest.mark.parametrize("target_visible_after_placement", [True, False])
async def test_same_color_placement_is_completed_without_claiming_visual_confirmation(
    block_color, target_color, target_visible_after_placement
):
    """六色及英文输入均不依赖同色候选显隐，步骤完成但不伪称复测通过。"""
    ctx = _env(_PlacementBackend(target_visible_after_placement=target_visible_after_placement))
    runner = AssemblyTaskRunner(ctx, make_cancel())

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color=block_color, target_color=target_color),
        total=1,
        motion=_motion(ctx),
    )

    assert ok is True
    assert ctx.workspace.is_tray_occupied(to_zh(target_color))
    await ctx.announcer.wait_idle()  # 步首预告经 Announcer 异步播出
    assert not any("放置异常" in text for text in ctx.speech.spoken)
    assert any("同色不可视觉判定" in message for _, _, message in ctx.log_recorder.logs)


@pytest.mark.asyncio
async def test_different_color_placement_keeps_visual_success_flow():
    """异色托盘色消失时，维持既有复测成功语义。"""
    ctx = _env(_PlacementBackend(target_visible_after_placement=False))
    runner = AssemblyTaskRunner(ctx, make_cancel())

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color="红", target_color="黄"), total=1, motion=_motion(ctx)
    )

    assert ok is True
    assert ctx.workspace.is_tray_occupied("黄")
    await ctx.announcer.wait_idle()
    assert not any("放置异常" in text for text in ctx.speech.spoken)
    assert any("复测通过" in message for _, _, message in ctx.log_recorder.logs)


@pytest.mark.asyncio
async def test_different_color_visible_tray_is_failed_and_protected():
    """异色托盘色仍可见时维持异常结论，同时保护目标位置不再触碰。"""
    gui = _Gui()
    ctx = _env(_PlacementBackend(target_visible_after_placement=True), gui=gui)
    runner = AssemblyTaskRunner(ctx, make_cancel())

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color="红", target_color="黄"), total=1, motion=_motion(ctx)
    )

    assert ok is False
    assert ctx.workspace.is_tray_occupied("黄")
    # 失败步只发 step_failed，不发 step_completed（旧 push_progress 语义收编，issue #393）
    assert [a.kind for a in gui.activities] == [TaskActivityKind.STEP_STARTED, TaskActivityKind.STEP_FAILED]
    await ctx.announcer.wait_idle()
    assert any("放置异常" in text for text in ctx.speech.spoken)
    assert any("复测异常" in message for _, _, message in ctx.log_recorder.logs)
    assert not any("完成" in message for _, _, message in ctx.log_recorder.logs)


@pytest.mark.asyncio
async def test_place_command_failure_does_not_mark_target_occupied():
    """机械臂放置命令失败时异常上浮，且不提前污染占用状态。"""
    ctx = _env(
        _PlacementBackend(target_visible_after_placement=False),
        robot=_Robot(fail_place=True),
    )
    runner = AssemblyTaskRunner(ctx, make_cancel())

    with pytest.raises(RuntimeError, match="模拟放置失败"):
        await runner.execute_one(AssemblyTask(seq=1, block_color="红", target_color="黄"), total=1, motion=_motion(ctx))

    assert not ctx.workspace.is_tray_occupied("黄")
