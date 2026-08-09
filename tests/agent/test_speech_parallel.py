"""复述播报与建图并行测试（issue #189，#180 问题 A 诊断定案）。

时序不变量：
- 建图移动（mapping MOVEJ）开始时，复述播报未完成（create_task 后台并行，不得顺序阻塞）；
- 进单步循环（首个 GRIP）前，复述已收口（await recap_task + wait_for_tts_done）；
- capture_positions=1（无建图）时收口仍先于第 1 步抓放；
- 停止路径调用 cancel_speak 打断在途播报。

request_id 单槽（speech/client.py）：收口完成前不得出现下一次 speak，
否则新 speak 覆盖 _tts_request_id，tts.finished 精确匹配错位。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

# 复用 test_agent_flow 的 Mock 群（tests/agent 目录入 sys.path，同 test_mapping_guard 惯例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import MockSpeech, make_ctx  # noqa: E402

from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.agent.state import AgentState  # noqa: E402
from embodied_agent.agent.tasks import AssemblyTaskRunner  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402


class BlockingRecapSpeech(MockSpeech):
    """复述播报可阻塞的语音 mock：含"装配指令"的 speak 挂起，直到测试放行。

    events 为时序日志（recap_start/recap_end/wait_tts/cancel_speak）；
    grip_count_at_join 记录 wait_for_tts_done 被调用时机器人已发出的 GRIP 数，
    用于断言"收口先于首次抓放"这一跨域时序（语音事件与机器人指令共序）。
    """

    def __init__(self, events: list[str], robot):
        super().__init__()
        self.events = events
        self._robot = robot
        self.recap_started = asyncio.Event()
        self.recap_release = asyncio.Event()
        self.cancelled = 0
        self.grip_count_at_join: int | None = None

    async def speak(self, text):
        self.spoken.append(text)
        if "装配指令" in text:
            self.events.append("recap_start")
            self.recap_started.set()
            await self.recap_release.wait()
            self.events.append("recap_end")

    async def wait_for_tts_done(self, timeout=30.0):
        self.events.append("wait_tts")
        if self.grip_count_at_join is None:
            self.grip_count_at_join = self._robot.commands.count("GRIP")
        return True

    async def cancel_speak(self):
        self.cancelled += 1
        self.events.append("cancel_speak")


async def _wait_commands(robot, cmd: str, count: int) -> None:
    """轮询等待机器人指令数达标（配合 asyncio.wait_for 限时，失败即断言时序不成立）。"""
    while robot.commands.count(cmd) < count:
        await asyncio.sleep(0.01)


_TASKS = [
    AssemblyTask(seq=1, block_color="红", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_color="红"),
]


class TestRecapParallelMapping:
    """复述 create_task 后台并行 + 进循环前收口（issue #189 验收 1）。"""

    @pytest.mark.asyncio
    async def test_mapping_runs_while_recap_inflight_and_joined_before_loop(self, tmp_path):
        """capture_positions=3：建图 MOVEJ 发生时复述未完成；首个 GRIP 前已收口。"""
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=_TASKS)
        ctx.config.capture_positions = 3
        events: list[str] = []
        speech = BlockingRecapSpeech(events, robot)
        ctx.speech = speech

        runner = AssemblyTaskRunner(ctx)
        run_task = asyncio.create_task(runner.start())
        try:
            # 复述已发起（后台并行）
            await asyncio.wait_for(speech.recap_started.wait(), timeout=5)
            # 建图的第一个站位移动已发生（第 1 个 MOVEJ 是 task_card_obs，第 2 个起是建图站位）
            await asyncio.wait_for(_wait_commands(robot, "MOVEJ", 2), timeout=5)
            # 关键断言：建图开始时复述尚未完成 → 并行成立（顺序阻塞实现到不了这里）
            assert "recap_end" not in events

            speech.recap_release.set()
            assert await asyncio.wait_for(run_task, timeout=10) is True
        finally:
            speech.recap_release.set()
            if not run_task.done():
                run_task.cancel()

        # 收口时序：speak 完成后才有 wait_tts；wait_tts 时尚未发出任何 GRIP → 收口先于单步循环
        assert events.index("recap_end") < events.index("wait_tts")
        assert speech.grip_count_at_join == 0
        # 全流程仍完整：两轮抓放 + 复述只播一次
        assert robot.commands.count("GRIP") == 2
        assert len([s for s in speech.spoken if "装配指令" in s]) == 1

    @pytest.mark.asyncio
    async def test_capture_positions_1_recap_still_joined_before_first_pick(self, tmp_path):
        """capture_positions=1：无建图，复述不挡住第 1 步的前提仍是先收口（issue #189 验收 4）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        assert ctx.config.capture_positions == 1  # make_ctx 默认单点路径
        events: list[str] = []
        speech = BlockingRecapSpeech(events, robot)
        ctx.speech = speech

        runner = AssemblyTaskRunner(ctx)
        run_task = asyncio.create_task(runner.start())
        try:
            await asyncio.wait_for(speech.recap_started.wait(), timeout=5)
            await asyncio.sleep(0.1)  # 给"漏收口"的错误实现留出抢跑窗口
            assert robot.commands.count("GRIP") == 0  # 复述未收口，不得进入抓放

            speech.recap_release.set()
            assert await asyncio.wait_for(run_task, timeout=10) is True
        finally:
            speech.recap_release.set()
            if not run_task.done():
                run_task.cancel()

        assert speech.grip_count_at_join == 0
        assert robot.commands.count("GRIP") == 1
        assert ctx.workspace.placement_of("红") == "黄"
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}


class TestStopCancelsSpeech:
    """停止路径打断在途播报（issue #189 验收 3）。"""

    @pytest.mark.asyncio
    async def test_stop_cancels_inflight_recap(self, tmp_path):
        """并行复述在途时喊停止：任务取消 + cancel_speak + 复位回 IDLE。"""
        ctx, _, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=_TASKS)
        events: list[str] = []
        speech = BlockingRecapSpeech(events, robot)
        ctx.speech = speech

        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        assert orch.state == AgentState.EXECUTING_TASK2
        # 复述已在途（并行后台播报中）
        await asyncio.wait_for(speech.recap_started.wait(), timeout=5)
        try:
            await orch.handle_stop()
        finally:
            speech.recap_release.set()  # 放行后台复述任务，避免悬挂

        assert orch.state == AgentState.IDLE
        assert speech.cancelled == 1  # 停止路径必须打断在途播报
        assert any("stopped.wav" in f for f in speech.files)  # 既有停止回报行为不变
