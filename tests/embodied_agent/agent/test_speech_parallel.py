# SPDX-License-Identifier: Apache-2.0
"""播报与运动并行 + Announcer 串行纪律测试（issue #340，承接并反转 issue #189 的时序不变量）。

新时序不变量：
- 总起句/步首预告 announce 入队即返：播报在途（未播完）时建图移动与首个 GRIP 照常发生
  ——运动不等播报（#340 核心收益；#189 的"进循环前收口"不变量退役）；
- 单槽串行收敛为 Announcer 内部机制：上一条未播完时，下一条不得发出（FIFO 零重叠）；
- 停止路径 cancel：清空未播队列（排队中的预告被丢弃，绝不补播）+ 掐断在途播报。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

# 复用 test_agent_flow 的 Mock 群（tests/agent 目录入 sys.path，同 test_mapping_guard 惯例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
# speech 目录入 sys.path（speech_testkit 语音替身，issue #682 收敛）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import (  # noqa: E402
    FakeExplorer,
    carried_tray_frame,
    make_assembly_runner,
    recheck_frame,
)
from test_agent_flow import drive_orchestrator, make_ctx  # noqa: E402

from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.agent.state import AgentState  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.speech.client.announcer import Announcer  # noqa: E402


class BlockingSpeech(FakeSpeechClient):
    """总起句播完事件可挂起的语音 mock：speak 立即返回，wait_for_tts_done 挂起直到放行。

    对齐真实客户端时序：speak 的 HTTP 响应返回 ≠ 播完，tts.finished 事件才标志播完。
    只有总起句（含"装配指令"）的播完被挂起，其余播报即发即完——start_task2.wav、
    stopped.wav 等无关播报不得被误挂。cancel_speak 放行 = 真实 tts.cancelled 置位。
    """

    def __init__(self, events: list[str]):
        super().__init__()
        self.events = events
        self.cancelled = 0
        self.playback_released = asyncio.Event()
        self._gated = False

    async def speak(self, text):
        self.spoken.append(text)
        self.events.append(f"speak:{text}")
        if "装配指令" in text:
            self._gated = True
            self.playback_released.clear()

    async def wait_for_tts_done(self, timeout=30.0):
        if self._gated:
            await self.playback_released.wait()
            self._gated = False
        return True

    async def cancel_speak(self):
        self.cancelled += 1
        self.events.append("cancel_speak")
        self.playback_released.set()


_TASKS = [
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
]


def _wire_blocking_speech(ctx, events: list[str]) -> BlockingSpeech:
    speech = BlockingSpeech(events)
    ctx.speech = speech
    ctx.announcer = Announcer(speech)  # 播报唯一入口：替换必须作用于 announcer 的客户端
    return speech


def _explorer_two_steps() -> FakeExplorer:
    """两步装配帧脚本：bootstrap 确认快照 + 每步复检帧（块色落槽，无异常播报）
    + 入槽携带复核帧（#1338 §6 tray 路径：目标侧照片确认被携带块可见）。

    source_blocks 供两步源块色（#1362：开局建档与单步定位的源区独立块集合）。"""
    steps = [("红", "黄"), ("绿", "红")]
    return FakeExplorer(
        frames={
            "placement_check": [recheck_frame(b, t) for b, t in steps],
            "carried_recheck": [carried_tray_frame(b, t) for b, t in steps],
        },
        source_blocks=("RED", "GREEN"),
    )


class TestMotionDoesNotWaitForSpeech:
    """运动不等播报（issue #340 核心）：总起句在途时建图与首步抓放照常发生。"""

    @pytest.mark.asyncio
    async def test_bootstrap_and_first_pick_run_while_opening_inflight(self, tmp_path, wait_until):
        """总起句未播完时 bootstrap 探索移动（target 先验采样）与首个 GRIP 均已发生
        （#1333 W3b v2：旧 capture_positions 建图分支由 explorer bootstrap 取代）。"""
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=_TASKS)
        events: list[str] = []
        speech = _wire_blocking_speech(ctx, events)

        runner = make_assembly_runner(ctx, explorer=_explorer_two_steps())
        run_task = asyncio.create_task(runner.start())
        try:
            # 总起句已在途（Announcer 消费中，播完事件未放行）
            await wait_until(lambda: len(speech.spoken) >= 1, timeout=5)
            assert speech.spoken == ["识别完成，我将执行以下装配指令，共 2 步。"]
            # bootstrap 采样移动与首个抓放在总起句在途期间照常发生（运动不等播报）
            await wait_until(lambda: robot.commands.count("MOVEJ") >= 2, timeout=5)
            await wait_until(lambda: robot.commands.count("GRIP") >= 1, timeout=5)

            speech.playback_released.set()
            assert await asyncio.wait_for(run_task, timeout=10) is True
        finally:
            speech.playback_released.set()
            if not run_task.done():
                run_task.cancel()

        # 全流程完整：两轮抓放；播报严格 FIFO：总起句 → 分句按任务序
        assert robot.commands.count("GRIP") == 2
        await ctx.announcer.wait_idle()
        assert speech.spoken[:3] == [
            "识别完成，我将执行以下装配指令，共 2 步。",
            "第1步，把红方块放到黄托盘上。",
            "第2步，把绿方块放到红托盘上。",
        ]

    @pytest.mark.asyncio
    async def test_first_pick_runs_while_opening_inflight_single_step(self, tmp_path, wait_until):
        """单步任务：总起句未播完时第 1 步抓放照样执行——#189 的"收口先于首次
        抓放"不变量被 #340 正式反转（bootstrap 恒在，旧开关分支退役）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        events: list[str] = []
        speech = _wire_blocking_speech(ctx, events)

        runner = make_assembly_runner(
            ctx,
            explorer=FakeExplorer(
                frames={
                    "placement_check": [recheck_frame("红", "黄")],
                    # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
                    "carried_recheck": [carried_tray_frame("红", "黄")],
                },
                source_blocks=("RED",),
            ),
        )
        run_task = asyncio.create_task(runner.start())
        try:
            await wait_until(lambda: len(speech.spoken) >= 1, timeout=5)
            # 总起句在途（未放行）：GRIP 仍然发生——运动不再等播报收口
            await wait_until(lambda: robot.commands.count("GRIP") >= 1, timeout=5)

            speech.playback_released.set()
            assert await asyncio.wait_for(run_task, timeout=10) is True
        finally:
            speech.playback_released.set()
            if not run_task.done():
                run_task.cancel()

        assert robot.commands.count("GRIP") == 1
        # 实例色由单步 register_instance_color 登记（无需测试侧补装配）
        assert ctx.workspace.placement_of("红") == "黄"


class TestAnnouncerFifo:
    """单槽串行（Announcer 内部机制）：上一条未播完时下一条不得发出。"""

    @pytest.mark.asyncio
    async def test_preview_not_sent_until_opening_finished(self, tmp_path, wait_until):
        """总起句在途期间，步首预告已在步首触发但不得发出（FIFO 零重叠）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        events: list[str] = []
        speech = _wire_blocking_speech(ctx, events)

        runner = make_assembly_runner(
            ctx,
            explorer=FakeExplorer(
                frames={
                    "placement_check": [recheck_frame("红", "黄")],
                    # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
                    "carried_recheck": [carried_tray_frame("红", "黄")],
                },
                source_blocks=("RED",),
            ),
        )
        run_task = asyncio.create_task(runner.start())
        try:
            await wait_until(lambda: len(speech.spoken) >= 1, timeout=5)
            # 第 1 步已开跑（预告已入队），但总起句未播完 → 预告不得发出
            await wait_until(lambda: robot.commands.count("GRIP") >= 1, timeout=5)
            assert speech.spoken == ["识别完成，我将执行以下装配指令，共 1 步。"]

            speech.playback_released.set()
            assert await asyncio.wait_for(run_task, timeout=10) is True
        finally:
            speech.playback_released.set()
            if not run_task.done():
                run_task.cancel()

        await ctx.announcer.wait_idle()
        assert speech.spoken == [
            "识别完成，我将执行以下装配指令，共 1 步。",
            "第1步，把红方块放到黄托盘上。",
        ]


class TestStopCancelsSpeech:
    """停止路径打断播报（issue #340）：清未播队列 + 掐在途。"""

    @pytest.mark.asyncio
    async def test_stop_clears_queue_and_interrupts_inflight(self, tmp_path, wait_until):
        """总起句在途 + 预告排队时喊停止：任务取消 + cancel_speak + 未播预告被丢弃 + stopped.wav 照播。"""
        # move_delay 拖慢运动：新流程无收口阻塞点，零延迟任务会在停止前跑完
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=_TASKS, move_delay=0.3)
        events: list[str] = []
        speech = _wire_blocking_speech(ctx, events)

        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            assert orch.state == AgentState.EXECUTING_TASK2
            # 总起句在途，且任务已开跑（首个运动命令 = bootstrap 采样移动）
            await wait_until(lambda: len(speech.spoken) >= 1, timeout=5)
            await wait_until(lambda: robot.commands.count("MOVEJ") >= 1, timeout=5)

            await orch.handle_stop()

            assert orch.state == AgentState.IDLE
            assert speech.cancelled == 1  # 停止路径必须掐断在途播报
            # 排队中的步首预告被清空丢弃：绝不补播
            assert not any(s.startswith("第") for s in speech.spoken)
        assert any("stopped.wav" in f for f in speech.files)  # 既有停止回报行为不变
