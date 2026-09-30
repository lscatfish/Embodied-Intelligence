# SPDX-License-Identifier: Apache-2.0
"""任务二：智能装配。"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

from embodied_agent.agent.context import CancellationGuard, TaskCancelledError
from embodied_agent.agent.tasks.assembly.models import (
    AssemblyPhase,
    AssemblyStepFailure,
    AssemblyStepState,
    PlacementConfirmation,
    RecoveryDisposition,
    RecoveryOutcome,
)
from embodied_agent.agent.tasks.assembly.prior import AssemblyPositionPriorBuilder
from embodied_agent.agent.tasks.assembly.recovery import LANDING_EVIDENCE_FAILURES, AssemblyRecovery, is_hard_fault
from embodied_agent.agent.tasks.assembly.report import (
    ABORTED_INTERRUPTED_REASON,
    ABORTED_UNEXECUTED_REASON,
    StepOutcome,
    TaskRunStatus,
    summarize_steps,
)
from embodied_agent.agent.tasks.assembly.sequence import AssemblySequenceError
from embodied_agent.agent.tasks.assembly.step import AssemblyStepExecutor
from embodied_agent.agent.tasks.base import BaseTask, HaltRequired
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.agent.workspace import BoardAlignResult
from embodied_agent.ai.models import AssemblyResult, AssemblyTask
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher
    from embodied_agent.motion.flows.task2 import Task2Motion
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.vision.surface_geometry import TaskGeometry

_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.FAILED: "复测异常",
    PlacementConfirmation.INDETERMINATE: "同色不可视觉判定",
}

# 资源/前置条件不满足（工包 E）：不发起运动，归 blocked（静默，与依赖阻断同通道，
# 报告 reason 留痕；不进 STEP_SKIPPED 播报——其文案映射无这些原因词，宁停不猜）
_BLOCKED_FAILURES = frozenset(
    {
        AssemblyStepFailure.BLOCK_CONSUMED,
        AssemblyStepFailure.SUPPORT_UNCONFIRMED,
        AssemblyStepFailure.SUPPORT_OCCUPIED,
        AssemblyStepFailure.SUPPORT_NOT_FOUND,
    }
)

# 严重失败（已动机械臂或不可恢复的执行态）：failed 通道，播报中性收尾
# （2026-09-28 决赛裁决：不暴露失败措辞，细节走 GUI/日志）。
# 持块中承载失守不走 result：上层仍被持有，经 AssemblySequenceError（phase=carried）
# 中止整卡交工包 F 恢复（序列 run_stack 内裁决）
_FAILED_FAILURES = frozenset(
    {
        AssemblyStepFailure.PLACEMENT_FAILED,
        AssemblyStepFailure.SURFACE_BACKEND_UNAVAILABLE,
    }
)

# 持块/在途阶段（工包 F，issue #1815）：物理状态不允许无持块自动收尾，
# 停止/异常必须 ERROR 停留等待显式复位（RELEASED 含在内——release 回执 ≠
# 物理释放，issue #207，复检完成前去向不明）
_IN_FLIGHT_PHASES = frozenset(
    {
        AssemblyPhase.PICK_IN_PROGRESS,
        AssemblyPhase.CARRIED,
        AssemblyPhase.PLACE_IN_PROGRESS,
        AssemblyPhase.RELEASED,
    }
)


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 逐条抓取放置 → 整卡报告。

    协调者保留核心 AgentContext；单步执行/建档深模块经构造期窄依赖装配
    （issue #429）。board_follow/visual_search 为显式可选接线：registry 工厂
    生产恒接线；None = 未接线旧行为边界（测试锁定）。

    结果语义（issue #1809）：每步产出 ``StepOutcome``（completed/skipped/failed/
    blocked/unresolved），整卡由唯一纯函数 ``summarize_steps`` 汇总；``start()``
    仅整卡全成功返回 True。block 目标在工包 E（issue #1814）起走真实叠放序列
    （等高接线齐备时）；接线不可用显式 failed（surface_backend_unavailable），
    不发起运动、不冒充成功。序列异常（AssemblySequenceError，携带 phase）原样
    上抛，恢复编排归工包 F。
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
        recovery: AssemblyRecovery | None = None,
        preset_steps: list[AssemblyTask] | None = None,
    ):
        super().__init__(ctx)
        self._cancel = cancel
        self._board_follow = board_follow
        self._visual_search = visual_search
        self._recovery = recovery
        # 注入式命令（2026-09-30 用户裁决）：清单直给时跳过任务卡拍照与 AI 解析；
        # None = 生产链路（语音/文字），恒走拍照解析
        self._preset_steps = preset_steps
        # 最近执行步的显式状态（工包 F）：automatic_recovery_allowed /
        # requires_reset 的唯一派生源（不散落多个 booleans）
        self._current_state: AssemblyStepState | None = None
        self._geometry: TaskGeometry | None = None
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

    # ─── 物理处置派生（工包 F，issue #1815）───

    @property
    def automatic_recovery_allowed(self) -> bool:
        """是否允许无持块自动收尾：只按最近执行步的物理处置派生。

        恢复结论在场以其为准（returned/not_picked/released_at_target 允许，
        halted 不允许）；否则按 phase：before_pick/rechecked（已复检）允许，
        持块/在途/去向不明不允许。
        """
        state = self._current_state
        if state is None:
            return True
        if state.recovery is not None:
            return state.recovery.kind is not RecoveryDisposition.HALTED
        return state.phase not in _IN_FLIGHT_PHASES

    @property
    def requires_reset(self) -> bool:
        """是否须显式复位才可继续：halted 处置或持块/在途阶段派生。"""
        state = self._current_state
        if state is None:
            return False
        if state.recovery is not None:
            return state.recovery.kind is RecoveryDisposition.HALTED
        return state.phase in _IN_FLIGHT_PHASES

    async def start(self) -> bool:
        ctx = self.ctx
        motion = self._bind_motion(await ctx.motion.start_task2())
        started = time.monotonic()
        self._cancel.checkpoint()
        ctx.workspace.reset_game()  # 新一局：清空工作区（已放置/占用/建图先验）
        # 本局任务几何冻结一次（工包 E，issue #1814）：等高接线齐备（OpenCV 后端 +
        # 平面存档）时逐步共享同一快照；不可用时保持 None（VM 兼容路径/叠放不可执行）
        self._geometry = self._freeze_geometry()

        if self._preset_steps is not None:
            # 1'. 注入式命令：清单直给（GUI /api/task/direct），跳过任务卡拍照与
            # AI 解析；证据链照走（raw = 注入清单 JSON，model 名标 direct-inject）
            result = AssemblyResult(
                tasks=list(self._preset_steps),
                card_total=len(self._preset_steps),
                success=True,
                raw=json.dumps([asdict(t) for t in self._preset_steps], ensure_ascii=False),
            )
            self._cancel.checkpoint()
            await ctx.evidence.save_ai_raw("assembly", "direct-inject", result.raw)
            await ctx.evidence.save_assembly(result, "direct-inject")
        else:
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
            await self._position_prior.build(motion=motion)  # 恒全六槽建档（#1944），与卡内容无关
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
            # 决赛裁决（2026-09-28 用户）：结算播报不用「失败」字眼
            ctx.announcer.announce("本次装配未完成，成功0步")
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
                # 依赖阻断改物理裁决（#1947，2026-09-26 实机）：承载步未完成但入槽
                # 记录在场（放置动作后即记录、复测失败不回滚）时放行执行，由承载
                # 定位现拍裁决——记录 hint 按绝对坐标择近，源区同色块天然被距离
                # 排除；找不到走既有 SUPPORT_NOT_FOUND 失败路径。实测背景：红块
                # 放置完美被副位复测误报失败，旧短路逻辑又误跳过叠放步连丢 2 步。
                if dep_seq == 0:
                    blocked_reason = "承载方块在任务卡中无放置步骤"
                elif holder_outcome is None:
                    blocked_reason = f"承载步骤（第{dep_seq}步）未执行"
                elif holder_outcome.status != "completed" and (
                    self.ctx.workspace.placement_record_for_support(to_zh(task.target_color)) is None
                ):
                    blocked_reason = f"承载方块未放置（第{dep_seq}步未完成）"
                else:
                    blocked_reason = None
                    if holder_outcome is not None and holder_outcome.status != "completed":
                        self.ctx.log(
                            "agent",
                            "dependency_physical_adjudication",
                            f"承载步骤（第{dep_seq}步）未完成但入槽记录在场，放行承载定位物理裁决",
                        )
                if blocked_reason is not None:
                    outcome = StepOutcome(
                        status="blocked",
                        seq=seq,
                        source_kind="block",
                        source_color=to_zh(task.block_color),
                        target_kind=task.target_kind,
                        target_color=to_zh(task.target_color),
                        reason=blocked_reason,
                        dependency_seq=dep_seq if dep_seq else None,
                    )
                    steps.append(outcome)
                    outcomes_by_seq[seq] = outcome
                    continue
            outcome = await self.execute_one(task, card_total, motion=motion)
            if dep_seq:
                # 成功/失败步同样携带承载步骤序号（#1844）：block 目标步报告语义统一，
                # 读报告可直查叠放引用第几步承载；tray 目标（dep_seq=None）不带
                outcome = replace(outcome, dependency_seq=dep_seq)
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

    async def execute_one(self, task: AssemblyTask, total: int, *, motion: Task2Motion) -> StepOutcome:
        """执行一条装配指令（抓 block_color 放到 target）。返回逐步结果（issue #1809）。"""
        ctx = self.ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        # 任务几何惰性冻结（工包 E）：start() 已冻结则零开销；execute_one 直调
        # （issue #803 公开入口，测试/运维路径）时补冻结一次
        if self._geometry is None:
            self._geometry = self._freeze_geometry()
        self._current_state = None  # 每步重置（工包 F）：派生只看最近执行步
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
        # 本步状态由 task 层构造传入执行器（总评审 F1）：取消发生在序列任意阶段时
        # phase 已推进在本实例上，取消路径据此留痕——持块/在途 stop 的
        # requires_reset 派生不再丢失（此前只捕 AssemblySequenceError，取消时
        # 在途 phase 随局部 state 一起丢失，stop 会误走自动 RELEASE+HOME）
        state = AssemblyStepState(task=task)
        try:
            result = await self._step_executor.execute(task, motion=motion, geometry=self._geometry, state=state)
        except (TaskCancelledError, asyncio.CancelledError):
            # 取消不是异常路径（原样上抛，恢复归 orchestrator 停止链路），但当前步
            # 在途 phase 必须留痕：requires_reset 由此派生，orchestrator 据其转
            # ERROR 停留而非自动释放/回原点（程序取消不等价机械急停）
            self._current_state = state
            raise
        except AssemblySequenceError as exc:
            # 序列异常（通信/运动/几何失效）已带 phase 留痕（工包 E）；
            # 工包 F：持块/在途异常交恢复协调一次（不无限重试），处置留痕后
            # halted 抛 HaltRequired 进 ERROR 停留
            state = exc.state
            self._current_state = state
            if self._recovery is None:
                # 未接线恢复（测试边界）：维持既有上抛语义（不吞真实异常态）
                raise
            if is_hard_fault(exc):
                # 硬故障（运动/通信/几何，评审修复 SP1）：原始异常为 RobotCommandError/
                # ConnectionError/GeometryChangedError 时臂可能在途位置未知——不存在
                # 可证明安全的自动放回，不进入恢复运动，直接 halted 进 ERROR 停留
                outcome = RecoveryOutcome(kind=RecoveryDisposition.HALTED, reason=f"序列硬故障，不尝试移动放回: {exc}")
                state.recovery = outcome
                raise HaltRequired(outcome, step=task.seq, phase=state.phase.value, block_color=block_color) from exc
            if state.phase is AssemblyPhase.BEFORE_PICK:
                # 未抓取阶段的业务异常（归中失败/找槽异常等）：无持块、自动复位安全——
                # 本步 failed 留痕继续整卡（ADR 0030-3 整卡无业务停机），不派恢复运动
                return StepOutcome(
                    status="failed",
                    seq=task.seq,
                    source_kind="block",
                    source_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason="sequence_error_before_pick",
                    geometry_fingerprint=self._geometry_fingerprint(),
                )
            outcome = await self._run_recovery(task, total, state, motion=motion)
            if outcome.kind is RecoveryDisposition.HALTED:
                raise HaltRequired(outcome, step=task.seq, phase=state.phase.value, block_color=block_color) from exc
            # returned / not_picked：不执行该失败指令，本步 failed 留痕、
            # 独立步骤继续（依赖本步产物的步骤由既有依赖阻断逻辑跳过）
            return StepOutcome(
                status="failed",
                seq=task.seq,
                source_kind="block",
                source_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
                reason=f"sequence_error_{outcome.kind.value}",
                recovery=outcome.kind.value,
                geometry_fingerprint=self._geometry_fingerprint(),
                image_evidence=list(outcome.image_paths),
            )
        self._current_state = result.state
        # 释放后复检失败深查（工包 F + ADR 0030-2）：**仅无落点证据时**深查——
        # not_detected 才需要携带证据区分「仍持有→归还」与「已脱离→记失败」；
        # 位置超差/足迹越界/歪块的落点证据在案，不进携带检查（旧顺序 unknown
        # 分支先于落点证据判断，是 2026-09-24 实机五次停机的直接上游，#1921）；
        # 层判别自 2026-09-24 起只作诊断证据、不再产生失败，故不在深查触发集。
        # VM 兼容路径无几何/复检帧契约，维持既有 failed 通道
        deep_check_note: str | None = None
        recheck = result.state.recheck_measurement if result.state is not None else None
        needs_deep_check = recheck is not None and recheck.failure == "not_detected"
        if (
            result.failure is AssemblyStepFailure.PLACEMENT_FAILED
            and self._recovery is not None
            and result.state is not None
            and result.state.geometry is not None
            and needs_deep_check
        ):
            outcome = await self._run_recovery(task, total, result.state, motion=motion)
            if outcome.kind is RecoveryDisposition.HALTED:
                raise HaltRequired(outcome, step=task.seq, phase=result.state.phase.value, block_color=block_color)
            deep_check_note = outcome.kind.value
        elif (
            result.failure is AssemblyStepFailure.PLACEMENT_FAILED
            and recheck is not None
            and recheck.failure in LANDING_EVIDENCE_FAILURES
            and recheck.selected is not None
        ):
            # 落点证据在案（位置超差/足迹越界）：块已在支撑面上脱离工具——与深查
            # released_at_target 同事实，免深查直记（ADR 0030-2；播报/报告语义不变）
            deep_check_note = RecoveryDisposition.RELEASED_AT_TARGET.value
        if result.failure is not None:
            if result.failure in _BLOCKED_FAILURES:
                # 资源/前置不满足（工包 E）：blocked 静默留痕（同依赖阻断通道，不播报）
                return StepOutcome(
                    status="blocked",
                    seq=task.seq,
                    source_kind="block",
                    source_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=result.failure.value,
                    geometry_fingerprint=self._geometry_fingerprint(),
                )
            # failed 通道（工包 E）：复检失败 / 持块中承载失守 / 叠放接线不可用
            failed = result.failure in _FAILED_FAILURES
            if result.failure is AssemblyStepFailure.PLACEMENT_FAILED:
                ctx.log(
                    "agent",
                    "place_failed",
                    f"{block_color}→{target_color} 异常（{_CONFIRMATION_LOG_TEXT[result.confirmation]}）",
                )
            # announce_reason 仅区分 GUI 状态码口径（总评审 F3：深查已证脱离 vs
            # 常规复检失败）——2026-09-28 决赛裁决后两者播报同走中性收尾
            announce_reason = (
                "placement_failed_released" if deep_check_note == "released_at_target" else result.failure.value
            )
            self._emit_activity(
                TaskActivity(
                    kind=(TaskActivityKind.STEP_FAILED if failed else TaskActivityKind.STEP_SKIPPED),
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=announce_reason,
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
                recovery=deep_check_note
                if deep_check_note is not None
                else ("visual_search" if result.recovered else None),
                geometry_fingerprint=self._geometry_fingerprint(),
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
            geometry_fingerprint=self._geometry_fingerprint(),
            image_evidence=self._image_evidence(result),
        )

    async def _run_recovery(
        self, task: AssemblyTask, total: int, state: AssemblyStepState, *, motion: Task2Motion
    ) -> "RecoveryOutcome":
        """恢复协调单次入口（工包 F）：发 recovery 事件 → recover 一次 → 留痕 + 收口事件。

        消费 D 预留的 recovery_started/completed/halted 活动词表（推送 GUI，
        无播报文案——异常路径的语音提示由 orchestrator 的 ERROR 播报承担）。
        """
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        self._emit_activity(
            TaskActivity(
                kind=TaskActivityKind.RECOVERY_STARTED,
                step=task.seq,
                total=total,
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
            )
        )
        outcome = await self._recovery.recover(state, motion=motion)
        state.recovery = outcome
        self._emit_activity(
            TaskActivity(
                kind=(
                    TaskActivityKind.RECOVERY_COMPLETED
                    if outcome.kind is not RecoveryDisposition.HALTED
                    else TaskActivityKind.RECOVERY_HALTED
                ),
                step=task.seq,
                total=total,
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
                reason=outcome.kind.value,
            )
        )
        return outcome

    def _freeze_geometry(self) -> TaskGeometry | None:
        """本局任务几何冻结（工包 E）：等高接线齐备时一次冻结；不可用返回 None。

        surface_tasks_available 已隐含模型/平面存档检查；快照构造失败（数据
        非有限/块高非正等）属标定数据异常，如实上抛不降级。
        """
        if not self.ctx.vision.surface_tasks_available():
            return None
        return self.ctx.vision.geometry_snapshot()

    def _geometry_fingerprint(self) -> str | None:
        return self._geometry.fingerprint if self._geometry is not None else None

    @staticmethod
    def _image_evidence(result) -> list[str]:
        """本步图像证据路径（定位帧 + 复检/承载再测帧，去空去重）。

        工包 E 评审修复 SP-3：叠放步的 S+2H 复检帧与持块承载再测帧经
        ``recheck_image_paths`` 关联进本步证据（否则 GUI/报告只见 1 张源帧）。
        """
        paths = [
            selection.image_path
            for selection in (result.block_selection, result.tray_selection)
            if selection is not None and selection.image_path
        ]
        paths.extend(path for path in result.recheck_image_paths if path)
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
