# SPDX-License-Identifier: Apache-2.0
"""任务二单步结果与整卡报告（issue #1809）：summarize_steps 纯函数 + block 目标未接线短路。

纯函数层 L0（同层只锁一次，任务对象/报告落盘消费同一实现）；block 未接线
短路锁在 step 执行器公开面（不发起任何运动、不触碰工作区）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from embodied_agent.agent.tasks.assembly.report import (
    StepOutcome,
    TaskRunStatus,
    summarize_steps,
)
from embodied_agent.agent.tasks.assembly.step import (
    AssemblyStepExecutor,
    AssemblyStepFailure,
    AssemblyStepResult,
)
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot
from embodied_agent.motion.flows.task2 import Task2Motion

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import RecordingRobot, StepEnv, make_executor  # noqa: E402
from testkit_data import AWAY_POSE  # noqa: E402


def _outcome(status, seq, **overrides) -> StepOutcome:
    """逐步结果工厂（只填本批测试关心的字段）。"""
    defaults = {
        "source_kind": "block",
        "source_color": "红",
        "target_kind": "tray",
        "target_color": "黄",
    }
    defaults.update(overrides)
    return StepOutcome(status=status, seq=seq, **defaults)


class TestSummarizeSteps:
    """整卡汇总唯一纯函数（issue #1809）：全/部分/零成功与总数不变量。"""

    def test_all_completed_is_completed(self):
        steps = [_outcome("completed", 1), _outcome("completed", 2), _outcome("completed", 3)]
        report = summarize_steps(3, steps)

        assert report.status is TaskRunStatus.COMPLETED
        assert report.completed == 3
        assert report.uncompleted == 0

    def test_partial_is_completed_with_skips(self):
        steps = [_outcome("completed", 1), _outcome("skipped", 2), _outcome("blocked", 3)]
        report = summarize_steps(3, steps)

        assert report.status is TaskRunStatus.COMPLETED_WITH_SKIPS
        assert report.completed == 1
        assert report.uncompleted == 2

    def test_zero_completed_is_failed(self):
        steps = [_outcome("skipped", 1), _outcome("failed", 2), _outcome("unresolved", 3)]
        report = summarize_steps(3, steps)

        assert report.status is TaskRunStatus.FAILED
        assert report.completed == 0
        assert report.uncompleted == 3

    def test_unresolved_occupies_step_position(self):
        """unresolved 也占步骤位：card_total 含未决步，零完整步骤整体失败。"""
        steps = [_outcome("unresolved", 1), _outcome("skipped", 2)]
        report = summarize_steps(2, steps)

        assert report.status is TaskRunStatus.FAILED
        assert report.completed == 0

    def test_steps_count_must_equal_card_total(self):
        """总数必须等于 card_total：步骤数不齐时显式报错（防各算一次漂移）。"""
        with pytest.raises(ValueError, match="步骤数 2 与任务卡总数 3 不一致"):
            summarize_steps(3, [_outcome("completed", 1), _outcome("completed", 2)])


class TestBlockTargetWithoutSurfaceBackend:
    """block 目标在等高接线不可用时：执行入口显式 failed，不发起任何运动。

    工包 E（issue #1814）替换 issue #1809 的接线前短路：真实叠放序列需要
    OpenCV 后端 + 平面存档 + 归中测量接线；VM 形态（无等高能力）下 block
    目标仍不可执行，reason 换为 surface_backend_unavailable。
    """

    @staticmethod
    def _env() -> StepEnv:
        """step 级装配束：等高不可用短路在触碰视觉前返回，vision 用占位对象。

        评审修复 S-07：不传 None（消除对短路顺序的隐式依赖）——若未来短路顺序
        调整导致触碰视觉，将因缺方法显式失败，而非崩在 None 上。
        """
        ctx = StepEnv(robot=RecordingRobot(pose=AWAY_POSE), vision=SimpleNamespace())
        ctx.robot = RecordingRobot(pose=AWAY_POSE)
        return ctx

    @pytest.mark.asyncio
    async def test_block_target_failed_without_motion(self):
        ctx = self._env()
        executor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="蓝", target_kind="block", target_color="红"),
            motion=make_motion(ctx),
        )

        assert isinstance(result, AssemblyStepResult)
        assert result.failure is AssemblyStepFailure.SURFACE_BACKEND_UNAVAILABLE
        assert ctx.robot.calls == []  # 不发起任何运动
        assert not {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)}

    @pytest.mark.asyncio
    async def test_block_target_failure_value_is_contract_marker(self):
        """failure 枚举值即等高接线不可用的原因词（报告/播报契约）。"""
        ctx = self._env()
        executor: AssemblyStepExecutor = make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="蓝", target_kind="block", target_color="红"),
            motion=make_motion(ctx),
        )

        assert result.failure.value == "surface_backend_unavailable"


def make_motion(ctx) -> Task2Motion:
    snapshot = MotionConfigurationSnapshot(
        revision=1,
        assignments={action.id: action.default_profile for action in ACTION_CATALOG},
        confirmations=(),
    )
    return Task2Motion(ctx.robot, snapshot)
