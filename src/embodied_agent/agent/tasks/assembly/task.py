# SPDX-License-Identifier: Apache-2.0
"""任务二：智能装配。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING
from uuid import uuid4

from embodied_agent.agent.context import CancellationGuard, TaskCancelledError
from embodied_agent.agent.observation.models import RegionStatus
from embodied_agent.agent.tasks.assembly.step import (
    AssemblyStepExecutor,
    PlacementConfirmation,
)
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.agent.workspace import BoardAlignResult
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.observation.explorer import ObservationExplorer
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower

_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.INDETERMINATE: "不可视觉判定",
    PlacementConfirmation.ANOMALOUS: "复检异常(步仍成功)",
}


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 区域探索建基线 → 逐条抓取放置。

    协调者保留核心 AgentContext；单步执行/区域探索深模块经构造期窄依赖装配
    （issue #429）：explorer（观察域探索唯一 I/O 编排，必传——bootstrap 与
    单步采帧共用同一会话）；board_follow 为显式可选接线（registry 工厂生产
    恒接线；None = 未接线旧行为边界，触发时由 executor 显式报错）。
    """

    name = "task2"

    def __init__(
        self,
        ctx: AgentContext,
        cancel: CancellationGuard,
        *,
        explorer: ObservationExplorer,
        board_follow: BoardPoseFollower | None = None,
    ):
        super().__init__(ctx)
        self._cancel = cancel
        self._explorer = explorer
        self._board_follow = board_follow
        self._step_executor = AssemblyStepExecutor(
            robot=ctx.robot,
            vision=ctx.vision,
            workspace=ctx.workspace,
            log=ctx.log,
            cancel=cancel,
            config=ctx.config,
            sites=ctx.sites,
            explorer=explorer,
            follower=board_follow,
            multiview=ctx.multiview,
        )

    async def start(self) -> bool:
        ctx = self.ctx
        motion = self._bind_motion(await ctx.motion.start_task2())
        started = time.monotonic()
        self._cancel.checkpoint()
        ctx.workspace.reset_game()  # 新一局：清空工作区（已放置/占用/建图先验）
        session_id = uuid4().hex  # 一局一个探索会话（bootstrap 与单步采帧共享）

        # 1. 拍任务卡2 + 大模型解析装配指令
        await motion.move_to_task_card_observation()
        with image_stage_scope(ctx.vision, TaskImageStage("task_card")):
            image_path = await ctx.vision.capture_task_card()
        self._cancel.checkpoint()

        if not image_path:
            ctx.log("agent", "task2_capture_fail", "任务卡拍照失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_card_image("taskcard2", image_path)

        result = await ctx.ai.parse_assembly(image_path)
        ctx.evidence.save_ai_raw("assembly", ctx.ai.model_name, result.raw)
        self._cancel.checkpoint()

        if not result.success:
            ctx.log("agent", "task2_ai_fail", f"指令解析失败: {result.error}")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_assembly(result.tasks, ctx.ai.model_name, result.raw)

        # 2. 开场总起句（issue #340）：任务书"复述指令内容"由总起句 + 各步步首分句
        # 合计满足。announce 入队即返，播报与探索/装配运动并行——复述收口已退役，
        # 播报串行（单槽不变量）收敛为 Announcer 内部机制，业务侧无需任何等待
        recap = TaskActivity(kind=TaskActivityKind.RECAP, total=result.card_total)
        ctx.log("agent", "recap", recap.announcement_text())
        self._emit_activity(recap)

        # 3. bootstrap（#1333 W3b v2，无条件）：explorer 区域探索建立托盘基线
        # （旧 capture_positions 建图分支退役）。探索未确认 = 安全失败：不回退
        # 旧 waypoint、不猜区域、不执行抓放
        snapshot = await self._explorer.discover(
            session_id=session_id,
            required_role="tray_area",
            stage="assembly_bootstrap",
            motion=motion,
        )
        self._cancel.checkpoint()
        binding = snapshot.binding_for("tray_area")
        if binding is None or binding.status is not RegionStatus.CONFIRMED:
            reason = binding.reason if binding is not None else "无区域绑定"
            ctx.log("agent", "bootstrap_failed", f"托盘区探索未确认：{reason}")
            self._emit_activity(TaskActivity(kind=TaskActivityKind.AREA_EXPLORATION_FAILED, reason=reason))
            return False
        ctx.workspace.record_tray_baseline(snapshot)

        # 板位姿锚点对齐（issue #273/#311）：板在开局前被重摆时，补偿经验先对齐
        # 再生产；纯比对计算（无运动无拍照），可与总起句播报并行；裁决归任务二
        # 工作区 aggregate
        board_alignment = await ctx.workspace.align_at_game_start()
        self._cancel.checkpoint()
        if board_alignment is BoardAlignResult.FAILED:
            # 锚点比对不可重建：补偿经验与当前板位姿关系不明
            self._emit_activity(TaskActivity(kind=TaskActivityKind.ALIGN_FAILED))

        # 4. 逐条执行装配
        # 总步数显示消费 card_total（issue #1338 §四.5）：含 unresolved 的任务卡
        # 全量步数；执行迭代只走可执行步骤，unresolved/依赖阻断由 C2 收口
        total = result.card_total
        done = 0
        skipped = 0
        for task in result.tasks:
            self._cancel.checkpoint()
            ok = await self.execute_one(task, total, motion=motion, session_id=session_id)
            if ok:
                done += 1
            else:
                skipped += 1

        # 5. 完成：回报 + 回原点
        ctx.evidence.save_report(
            "task2",
            {
                "success": True,
                "duration_s": round(time.monotonic() - started, 2),
                "total": total,
                "done": done,
                "skipped": skipped,
                "tasks": [
                    {
                        "seq": t.seq,
                        "block_color": t.block_color,
                        "target_kind": t.target_kind,
                        "target_color": t.target_color,
                    }
                    for t in result.tasks
                ],
            },
        )
        ctx.announcer.announce_file(ctx.asset("task_done.wav"))
        self._emit_activity(TaskActivity(kind=TaskActivityKind.TASK_COMPLETED, total=total))
        await motion.return_home()
        return True

    # ─── 单条装配指令 ───

    async def execute_one(self, task: AssemblyTask, total: int, *, motion, session_id: str) -> bool:
        """执行一条装配指令（抓 block_color 放到 target_color）。返回是否成功。

        session_id 为本局探索会话（start() 生成，一局一个）；生产路径仅 start()
        内部调用，测试/运维直调传入任意会话 id（需先 discover 绑定同一会话）。
        """
        ctx = self.ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        # 步首预告（issue #340）：触发点唯一、每步恰好一次；重拍/复检等内部机制
        # 不产生播报。入队即返，整步运动与播报并行；Announcer FIFO 保证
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
        result = await self._step_executor.execute(task, motion=motion, session_id=session_id)
        if result.failure is not None:
            # 可预期失败（issue #273 中止不放置不毒化）：事件带 reason/abort_reason
            # 细分，播报文案由事件渲染（逐字锁定）
            self._emit_activity(
                TaskActivity(
                    kind=TaskActivityKind.STEP_SKIPPED,
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=result.failure.value,
                    abort_reason=result.abort_reason.value if result.abort_reason is not None else None,
                )
            )
            return False

        # 复检异常（#1333 复检四档 3/4）：步仍成功，先播异常句再发完成事件
        if result.confirmation is PlacementConfirmation.ANOMALOUS:
            self._emit_activity(
                TaskActivity(
                    kind=TaskActivityKind.PLACEMENT_ANOMALOUS,
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=result.anomaly_reason,
                )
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
        return True

    # ─── 辅助 ───

    def _emit_activity(self, activity: TaskActivity) -> None:
        """TaskActivity 单一发射口（issue #393）：播报文案由事件渲染（逐字锁定），
        同一事件推送 GUI 投影。播报 fire-and-forget（issue #340）：运动不等播报；
        Announcer FIFO 保证失败句先于下一步预告句播完，不串台不盖播。无播报文案
        的事件（step_completed / task_completed）只推送。"""
        text = activity.announcement_text()
        if text is not None:
            self.ctx.announcer.announce(text)
        if self.ctx.gui is not None:
            self.ctx.gui.push_activity(activity)


__all__ = ["AssemblyTaskRunner", "TaskCancelledError"]
