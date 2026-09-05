# SPDX-License-Identifier: Apache-2.0
"""同色方块压同色托盘后的放置确认回归测试（#1333 W3b v2 复检四档口径）。

同色不可判定走旧捷径（不采帧、INDETERMINATE）；异色走复检四档——本文件锁
复检帧证据与播报链路：槽上有预期色候选 = CONFIRMED（步完成）；显著偏离 =
ANOMALOUS（步仍成功 + PLACEMENT_ANOMALOUS 播报 + 关系标异常 + 占用保护在）。
复检四档的档间边界（容差/滑出口径）行为锁在 test_step_recheck_tiers.py。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot
from embodied_agent.motion.flows.task2 import Task2Motion
from robot_protocol.colors import to_en, to_zh

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    FakeExplorer,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    carried_tray_frame,
    make_cancel,
    recheck_frame,
    same_color_carried_frame,
    slot_priors,
)
from testkit_data import tray_baseline_submission  # noqa: E402


class _Vision(VmHeightSeam):
    """最小视觉替身：高度组装 seam + 槽底接触高度存档口径。"""

    def slot_floor_touch_z(self):
        return 0.06


class _Robot(RecordingRobot):
    """可注入放置失败的机械臂替身（其余同 RecordingRobot）。"""

    def __init__(self, *, fail_place: bool = False):
        super().__init__()
        self._fail_place = fail_place

    async def place_at(self, target, speeds=None, *, tray_key=None):
        if self._fail_place:
            raise RuntimeError("模拟放置失败")
        return await super().place_at(target, speeds, tray_key=tray_key)


class _Gui:
    """GuiProtocol fake（issue #393）：TaskActivity 事件留痕。"""

    def __init__(self):
        self.activities: list[TaskActivity] = []

    def push_activity(self, activity):
        self.activities.append(activity)


def _env(explorer: FakeExplorer, *, robot=None, gui=None) -> StepEnv:
    ctx = StepEnv(robot or _Robot(), _Vision(), gui=gui, explorer=explorer)
    # 生产调用序：runner.start() 的 explorer.bootstrap_tray 建基线（测试等价预置）
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    return ctx


def _motion(ctx) -> Task2Motion:
    return Task2Motion(
        ctx.robot,
        MotionConfigurationSnapshot(
            revision=1,
            assignments={action.id: action.default_profile for action in ACTION_CATALOG},
            confirmations=(),
        ),
    )


_SESSION = "same-color-test"


def _make_runner(ctx: StepEnv, explorer: FakeExplorer) -> AssemblyTaskRunner:
    """runner 装配（#1362 高度栈接线）+ 幂等开启高度会话（直调 execute_one 前置）。"""
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)
    return AssemblyTaskRunner(
        ctx,
        make_cancel(),
        explorer=explorer,
        heights=ctx.heights,
        height_builder=ctx.height_builder,
    )


# 六槽色（红橙黄绿蓝紫）有对应托盘槽；青/粉/棕是纯块色（#1333 九色分工），
# 无对应托盘 → 同色指令在新链路天然 TRAY_NOT_FOUND 跳过
_SLOT_COLORS = ("红", "橙", "黄", "绿", "蓝", "紫")
_BLOCK_ONLY_COLORS = ("青", "粉", "棕")


@pytest.mark.asyncio
@pytest.mark.parametrize("block_color,target_color", [(color, color) for color in _SLOT_COLORS] + [("RED", "RED")])
async def test_same_color_placement_is_completed_without_claiming_visual_confirmation(block_color, target_color):
    """同色六槽色及英文输入：走捷径不采帧，步骤完成但不伪称复测通过（INDETERMINATE）。"""
    explorer = FakeExplorer(
        frames={
            # 同色携带复核（#1338 §6 tray 路径）：被携带块与目标同色，候选偏移
            # 目标槽心成独立块（0 偏移会合并进槽观测，无法确认携带）
            "carried_recheck": [same_color_carried_frame(block_color)],
        },
        source_blocks=(to_en(block_color),),  # 源区独立块供给（#1362）
    )
    ctx = _env(explorer)
    runner = _make_runner(ctx, explorer)

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color=block_color, target_kind="tray", target_color=target_color),
        total=1,
        motion=_motion(ctx),
        session_id=_SESSION,
    )

    assert ok is True
    assert ctx.workspace.is_tray_occupied(to_zh(target_color))
    await ctx.announcer.wait_idle()  # 步首预告经 Announcer 异步播出
    assert not any("放置异常" in text for text in ctx.speech.spoken)
    assert any("不可视觉判定" in message for _, _, message in ctx.log_recorder.logs)
    # 同色捷径：复检不采帧（无 placement_check 帧）
    assert all(stage != "placement_check" for stage, _site, _session, _roles in explorer.observe_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("color", _BLOCK_ONLY_COLORS)
async def test_block_only_color_target_skips_as_tray_not_found(color):
    """纯块色目标（青/粉/棕无对应托盘槽，#1333 九色分工）：源区定位 + 抓取先完成
    （#1398 新顺序），目标侧携带单帧帧内无同色槽观测 → TRAY_NOT_FOUND 跳过，保持
    抬升不放置。"""
    explorer = FakeExplorer(source_blocks=(to_en(color),))  # 源区供给该色被携带块
    ctx = _env(explorer)
    runner = _make_runner(ctx, explorer)

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color=color, target_kind="tray", target_color=color),
        total=1,
        motion=_motion(ctx),
        session_id=_SESSION,
    )

    assert ok is False
    assert not ctx.workspace.is_tray_occupied(color)
    assert "pick" in ctx.robot.calls  # 源区定位 + 抓取先完成（#1398 新顺序）
    assert "place" not in ctx.robot.calls
    await ctx.announcer.wait_idle()
    assert any("托盘识别失败" in text for text in ctx.speech.spoken)


@pytest.mark.asyncio
async def test_different_color_block_on_slot_confirms():
    """异色块落槽：复检帧在预期槽位看到块色候选 → CONFIRMED，无异常播报。"""
    explorer = FakeExplorer(
        frames={
            "placement_check": [recheck_frame("红", "黄")],
            # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
            "carried_recheck": [carried_tray_frame("红", "黄")],
        },
        source_blocks=("RED",),
    )
    ctx = _env(explorer)
    runner = _make_runner(ctx, explorer)

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        total=1,
        motion=_motion(ctx),
        session_id=_SESSION,
    )

    assert ok is True
    assert ctx.workspace.is_tray_occupied("黄")
    await ctx.announcer.wait_idle()
    assert not any("放置异常" in text for text in ctx.speech.spoken)
    assert not any("滑出" in text for text in ctx.speech.spoken)
    assert any("复测通过" in message for _, _, message in ctx.log_recorder.logs)


@pytest.mark.asyncio
async def test_different_color_deviation_is_anomalous_but_protected():
    """异色块显著偏离（40mm，<滑出口径）：步仍成功（ok=True）+ PLACEMENT_ANOMALOUS
    播报偏离 + 关系标异常（占用保护在，不再触碰该目标位）。"""
    gui = _Gui()
    explorer = FakeExplorer(
        frames={
            "placement_check": [recheck_frame("红", "黄", offset_xy=(0.04, 0.0))],
            # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
            "carried_recheck": [carried_tray_frame("红", "黄")],
        },
        source_blocks=("RED",),
    )
    ctx = _env(explorer, gui=gui)
    runner = _make_runner(ctx, explorer)

    ok = await runner.execute_one(
        AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
        total=1,
        motion=_motion(ctx),
        session_id=_SESSION,
    )

    assert ok is True  # 档 3 步仍成功
    assert ctx.workspace.is_tray_occupied("黄")
    # 事件序：步首预告 → 复检异常（先于完成）→ 步完成（旧 step_failed 语义退役）
    assert [a.kind for a in gui.activities] == [
        TaskActivityKind.STEP_STARTED,
        TaskActivityKind.PLACEMENT_ANOMALOUS,
        TaskActivityKind.STEP_COMPLETED,
    ]
    assert gui.activities[1].reason == "deviation"
    await ctx.announcer.wait_idle()
    assert any("放置位置偏离" in text for text in ctx.speech.spoken)
    assert any("复检异常" in message for _, _, message in ctx.log_recorder.logs)


@pytest.mark.asyncio
async def test_place_command_failure_does_not_mark_target_occupied():
    """机械臂放置命令失败时异常上浮，且不提前污染占用状态。"""
    explorer = FakeExplorer(
        frames={
            "placement_check": [recheck_frame("红", "黄")],
            # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
            "carried_recheck": [carried_tray_frame("红", "黄")],
        },
        source_blocks=("RED",),
    )
    ctx = _env(explorer, robot=_Robot(fail_place=True))
    runner = _make_runner(ctx, explorer)

    with pytest.raises(RuntimeError, match="模拟放置失败"):
        await runner.execute_one(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            total=1,
            motion=_motion(ctx),
            session_id=_SESSION,
        )

    assert not ctx.workspace.is_tray_occupied("黄")
