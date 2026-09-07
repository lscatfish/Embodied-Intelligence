# SPDX-License-Identifier: Apache-2.0
"""任务二：智能装配。"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from embodied_agent.agent.context import CancellationGuard, TaskCancelledError
from embodied_agent.agent.tasks.assembly.prior import AssemblyPositionPriorBuilder
from embodied_agent.agent.tasks.assembly.report import (
    ABORTED_INTERRUPTED_REASON,
    ABORTED_UNEXECUTED_REASON,
    StepOutcome,
    TaskRunStatus,
    summarize_steps,
)
from embodied_agent.agent.tasks.assembly.step import (
    AssemblyStepExecutor,
    AssemblyStepFailure,
    PlacementConfirmation,
)
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.agent.workspace import BoardAlignResult
from embodied_agent.ai.models import AssemblyResult, AssemblyTask
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher
    from embodied_agent.motion.optical_centering import CenteredMeasurement

_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.FAILED: "复测异常",
    PlacementConfirmation.INDETERMINATE: "同色不可视觉判定",
}

# 叠放目标未接线契约标记（issue #1809）：动作票 E 接线后移除
_BLOCK_TARGET_UNSUPPORTED_REASON = "unsupported_until_stack_workpackage"


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 逐条抓取放置 → 整卡报告。

    协调者保留核心 AgentContext；单步执行/建档深模块经构造期窄依赖装配
    （issue #429）。board_follow/visual_search 为显式可选接线：registry 工厂
    生产恒接线；None = 未接线旧行为边界（测试锁定）。

    结果语义（issue #1809）：每步产出 ``StepOutcome``（completed/skipped/failed/
    blocked/unresolved），整卡由唯一纯函数 ``summarize_steps`` 汇总；``start()``
    仅整卡全成功返回 True。block 目标在动作票 E 接线前显式 failed（reason =
    ``unsupported_until_stack_workpackage``），不发起运动、不冒充成功。
    """

    name = "task2"

    def __init__(
        self,
        ctx: AgentContext,
        cancel: CancellationGuard,
        *,
        board_follow: BoardPoseFollower | None = None,
        visual_search: VisualSearcher | None = None,
        measurement: CenteredMeasurement | None = None,
    ):
        super().__init__(ctx)
        self._cancel = cancel
        self._board_follow = board_follow
        self._visual_search = visual_search
        self._position_prior = AssemblyPositionPriorBuilder(
            robot=ctx.robot,
            vision=ctx.vision,
            workspace=ctx.workspace,
            log=ctx.log,
            cancel=cancel,
        )
        self._step_executor = AssemblyStepExecutor(
            robot=ctx.robot,
            vision=ctx.vision,
            workspace=ctx.workspace,
            log=ctx.log,
            cancel=cancel,
            config=ctx.config,
            follower=board_follow,
            searcher=visual_search,
            measurement=measurement,
        )

    async def start(self) -> bool:
        ctx = self.ctx
        motion = self._bind_motion(await ctx.motion.start_task2())
        started = time.monotonic()
        self._cancel.checkpoint()
        ctx.workspace.reset_game()  # 新一局：清空工作区（已放置/占用/建图先验）

        # 1. 拍任务卡2 + 大模型解析装配指令
        await motion.move_to_task_card_observation()
        with image_stage_scope(ctx.vision, TaskImageStage("task_card")):
            image_path = await ctx.vision.capture_task_card()
        self._cancel.checkpoint()

        if not image_path:
            ctx.log("agent", "task2_capture_fail", "任务卡拍照失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        await ctx.evidence.save_card_image("taskcard2", image_path)

        result = await ctx.ai.parse_assembly(image_path)
        await ctx.evidence.save_ai_raw("assembly", ctx.ai.model_name, result.raw)
        self._cancel.checkpoint()
        # 装配指令 JSON 证据：成功/失败/整卡拒绝一律落盘（unresolved + issues 留痕）
        await ctx.evidence.save_assembly(result, ctx.ai.model_name)

        if not result.success:
            ctx.log("agent", "task2_ai_fail", f"指令解析失败: {result.error}")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False

        # 2. 开场总起句（issue #340）：任务书"复述指令内容"由总起句 + 各步步首分句
        # 合计满足。announce 入队即返，播报与建图/装配运动并行——复述收口已退役，
        # 播报串行（单槽不变量）收敛为 Announcer 内部机制，业务侧无需任何等待
        card_total = result.card_total
        recap = TaskActivity(kind=TaskActivityKind.RECAP, total=card_total)
        ctx.log("agent", "recap", recap.announcement_text())
        self._emit_activity(recap)

        # 3. 可选：3 点采样建图（CAPTURE_POSITIONS=3），与总起句播报并行
        board_alignment = BoardAlignResult.NOOP
        if ctx.config.capture_positions == 3:
            await self._position_prior.build(result.tasks, motion=motion)
            self._cancel.checkpoint()
            # 板位姿锚点对齐（issue #273/#311）：板在开局前被重摆时，补偿经验先对齐再生产；
            # 纯比对计算（无运动无拍照），可与总起句播报并行；裁决归任务二工作区 aggregate。
            # 跟随未接线（board_follow=None）维持旧行为边界：跳过对齐
            if self._board_follow is not None:
                board_alignment = await ctx.workspace.align_at_game_start()

        self._cancel.checkpoint()
        if board_alignment is BoardAlignResult.FAILED:
            # 锚点比对不可重建：补偿经验与当前板位姿关系不明
            self._emit_activity(TaskActivity(kind=TaskActivityKind.ALIGN_FAILED))

        # 4. 逐条执行装配（数组顺序即执行序；unresolved 也占步骤位）
        steps: list[StepOutcome] = []
        try:
            await self._run_steps(result, card_total, steps, motion=motion)
        except (Exception, asyncio.CancelledError):
            # 中途异常/取消：写已有 step 记录及未执行尾部，不发假 completed 事件；
            # 报告 I/O 失败不得阻止异常原样上抛（错误该抛就抛）
            self._fill_unexecuted_tail(steps, result, card_total)
            await self._save_runtime_report(result, card_total, steps, started)
            raise

        # 5. 完成：整卡报告 + 音频 + 回原点
        report = summarize_steps(card_total, steps)
        await self._save_runtime_report(result, card_total, steps, started)
        if report.status is TaskRunStatus.COMPLETED:
            ctx.announcer.announce_file(ctx.asset("task_done.wav"))
            self._emit_activity(TaskActivity(kind=TaskActivityKind.TASK_COMPLETED, total=card_total))
        elif report.status is TaskRunStatus.COMPLETED_WITH_SKIPS:
            ctx.announcer.announce(f"本次装配部分完成，成功{report.completed}步，未完成{report.uncompleted}步")
            self._emit_activity(TaskActivity(kind=TaskActivityKind.TASK_PARTIAL, total=card_total))
        else:
            ctx.announcer.announce(f"本次装配失败，成功0步，未完成{report.uncompleted}步")
            self._emit_activity(TaskActivity(kind=TaskActivityKind.TASK_FAILED, total=card_total))
        await motion.return_home()
        return report.status is TaskRunStatus.COMPLETED

    # ─── 整卡步骤编排 ───

    async def _run_steps(self, result: AssemblyResult, card_total: int, steps: list[StepOutcome], *, motion) -> None:
        """按数组顺序逐位执行并产出逐步结果（unresolved 也占步骤位，issue #1809）。

        ``steps`` 为调用方传入的共享列表（原地追加）：中途异常时调用方仍持有已执行
        步骤，可补记未执行尾部后写报告。依赖阻断：block 目标引用已入槽底层块（按色
        定位承载步骤，不依据固定"最后一步"）；承载步骤未完成时本步 blocked。
        """
        tasks_by_seq = {task.seq: task for task in result.tasks}
        unresolved_by_seq = {step.seq: step for step in result.unresolved_steps}
        # block 目标 → 承载其底层块（target_color 色块入槽那一步）的 tray 步骤序号；
        # 0 = 任务卡内无该承载步
        dep_map: dict[int, int] = {}
        for task in result.tasks:
            if task.target_kind != "block":
                continue
            holder = next(
                (t for t in result.tasks if t.target_kind == "tray" and t.block_color == task.target_color),
                None,
            )
            dep_map[task.seq] = holder.seq if holder is not None else 0

        outcomes_by_seq: dict[int, StepOutcome] = {}
        for seq in range(1, card_total + 1):
            self._cancel.checkpoint()
            unresolved = unresolved_by_seq.get(seq)
            if unresolved is not None:
                outcome = StepOutcome(
                    status="unresolved",
                    seq=seq,
                    source_kind="block",
                    source_color="",
                    target_kind="",
                    target_color="",
                    reason=unresolved.reason,
                )
                steps.append(outcome)
                outcomes_by_seq[seq] = outcome
                continue
            task = tasks_by_seq[seq]
            dep_seq = dep_map.get(seq)
            if dep_seq is not None:
                holder_outcome = outcomes_by_seq.get(dep_seq) if dep_seq else None
                if holder_outcome is None or holder_outcome.status != "completed":
                    if dep_seq == 0:
                        reason = "承载方块在任务卡中无放置步骤"
                    elif holder_outcome is None:
                        reason = f"承载步骤（第{dep_seq}步）未执行"
                    else:
                        reason = f"承载方块未放置（第{dep_seq}步未完成）"
                    outcome = StepOutcome(
                        status="blocked",
                        seq=seq,
                        source_kind="block",
                        source_color=to_zh(task.block_color),
                        target_kind=task.target_kind,
                        target_color=to_zh(task.target_color),
                        reason=reason,
                        dependency_seq=dep_seq if dep_seq else None,
                    )
                    steps.append(outcome)
                    outcomes_by_seq[seq] = outcome
                    continue
            outcome = await self.execute_one(task, card_total, motion=motion)
            steps.append(outcome)
            outcomes_by_seq[seq] = outcome

    def _fill_unexecuted_tail(self, steps: list[StepOutcome], result: AssemblyResult, card_total: int) -> None:
        """异常/取消中止后补记缺失步骤（issue #1809；评审修复 S-02）。

        ``steps`` 按序连续（1..len(steps) 前缀），故中断步 = len(steps)+1（该步已开始
        未完成，标 ``failed`` + 中断原因），其后未执行尾部标 ``blocked``（任务中止未
        执行），与「依赖阻断 blocked」语义分开表达。
        """
        existing = {step.seq for step in steps}
        interrupted_seq = len(steps) + 1
        for seq in range(1, card_total + 1):
            if seq in existing:
                continue
            task = next((t for t in result.tasks if t.seq == seq), None)
            interrupted = seq == interrupted_seq
            steps.append(
                StepOutcome(
                    status="failed" if interrupted else "blocked",
                    seq=seq,
                    source_kind="block",
                    source_color=to_zh(task.block_color) if task is not None else "",
                    target_kind=task.target_kind if task is not None else "",
                    target_color=to_zh(task.target_color) if task is not None else "",
                    reason=ABORTED_INTERRUPTED_REASON if interrupted else ABORTED_UNEXECUTED_REASON,
                )
            )
        steps.sort(key=lambda step: step.seq)

    async def _save_runtime_report(
        self, result: AssemblyResult, card_total: int, steps: list[StepOutcome], started: float
    ) -> None:
        """整卡报告落盘（唯一汇总入口，逐字一致消费 summarize_steps）。

        报告 I/O 失败不得触发不安全复位：只记录日志，不改变任务结果。
        """
        try:
            report = summarize_steps(card_total, steps)
            await self.ctx.evidence.save_report(
                "task2",
                {
                    "success": report.status is TaskRunStatus.COMPLETED,
                    "status": report.status.value,
                    "duration_s": round(time.monotonic() - started, 2),
                    "card_total": report.card_total,
                    "completed": report.completed,
                    "uncompleted": report.uncompleted,
                    "steps": [self._outcome_payload(step) for step in report.steps],
                },
            )
        except Exception as exc:  # noqa: BLE001 - 证据落盘失败只记录，不影响任务结果
            self.ctx.log("agent", "task2_report_fail", f"任务报告落盘失败: {exc}")

    @staticmethod
    def _outcome_payload(step: StepOutcome) -> dict:
        """逐步结果 → 报告 JSON 载荷（GUI/报告共用同一字段语义，issue #1809）。"""
        return {
            "seq": step.seq,
            "status": step.status,
            "source_kind": step.source_kind,
            "source_color": step.source_color,
            "target_kind": step.target_kind,
            "target_color": step.target_color,
            "reason": step.reason,
            "dependency_seq": step.dependency_seq,
            "recovery": step.recovery,
            "geometry_fingerprint": step.geometry_fingerprint,
            "image_evidence": list(step.image_evidence),
        }

    # ─── 单条装配指令 ───

    async def execute_one(self, task: AssemblyTask, total: int, *, motion) -> StepOutcome:
        """执行一条装配指令（抓 block_color 放到 target）。返回逐步结果（issue #1809）。"""
        ctx = self.ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        # 步首预告（issue #340）：触发点唯一、每步恰好一次；重拍/双帧复核/视觉搜索
        # 等内部机制不产生播报。入队即返，整步运动与播报并行；Announcer FIFO 保证
        # 上一条（含上一步失败句）播完才播本条，零重叠零重复
        self._emit_activity(
            TaskActivity(
                kind=TaskActivityKind.STEP_STARTED,
                step=task.seq,
                total=total,
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
            )
        )
        result = await self._step_executor.execute(task, motion=motion)
        if result.failure is not None:
            # 可预期失败（issue #273 中止不放置不毒化）：事件带 reason/abort_reason
            # 细分，播报文案由事件渲染（逐字锁定）；block 目标未接线属 failed，
            # 其余可预期失败归 skipped
            failed = result.failure in (
                AssemblyStepFailure.PLACEMENT_FAILED,
                AssemblyStepFailure.BLOCK_TARGET_UNSUPPORTED,
            )
            if result.failure is AssemblyStepFailure.PLACEMENT_FAILED:
                ctx.log(
                    "agent",
                    "place_failed",
                    f"{block_color}→{target_color} 异常（{_CONFIRMATION_LOG_TEXT[result.confirmation]}）",
                )
            self._emit_activity(
                TaskActivity(
                    kind=(TaskActivityKind.STEP_FAILED if failed else TaskActivityKind.STEP_SKIPPED),
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=result.failure.value,
                    abort_reason=result.abort_reason.value if result.abort_reason is not None else None,
                )
            )
            return StepOutcome(
                status="failed" if failed else "skipped",
                seq=task.seq,
                source_kind="block",
                source_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
                reason=result.failure.value,
                recovery="visual_search" if result.recovered else None,
                image_evidence=self._image_evidence(result),
            )

        # 成功：step_completed 事件收编旧 push_progress（robot.progress 已退役，issue #393）
        self._emit_activity(
            TaskActivity(
                kind=TaskActivityKind.STEP_COMPLETED,
                step=task.seq,
                total=total,
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
            )
        )
        ctx.log(
            "agent",
            "placed",
            f"{block_color}→{target_color} 完成（{_CONFIRMATION_LOG_TEXT[result.confirmation]}）",
        )
        return StepOutcome(
            status="completed",
            seq=task.seq,
            source_kind="block",
            source_color=block_color,
            target_kind=task.target_kind,
            target_color=target_color,
            recovery="visual_search" if result.recovered else None,
            image_evidence=self._image_evidence(result),
        )

    @staticmethod
    def _image_evidence(result) -> list[str]:
        """本步图像证据路径（定位/复检帧，去空去重）。"""
        paths = [
            selection.image_path
            for selection in (result.block_selection, result.tray_selection)
            if selection is not None and selection.image_path
        ]
        return list(dict.fromkeys(paths))

    # ─── 辅助 ───

    def _emit_activity(self, activity: TaskActivity) -> None:
        """TaskActivity 单一发射口（issue #393）：播报文案由事件渲染（逐字锁定），
        同一事件推送 GUI 投影。播报 fire-and-forget（issue #340）：运动不等播报；
        Announcer FIFO 保证失败句先于下一步预告句播完，不串台不盖播。无播报文案
        的事件（step_completed / task_completed / task_partial / task_failed）只推送。"""
        text = activity.announcement_text()
        if text is not None:
            self.ctx.announcer.announce(text)
        if self.ctx.gui is not None:
            self.ctx.gui.push_activity(activity)


__all__ = ["AssemblyTaskRunner", "TaskCancelledError"]
