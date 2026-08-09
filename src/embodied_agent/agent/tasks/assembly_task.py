"""任务二：智能装配。"""

from __future__ import annotations

import asyncio
import time

from embodied_agent.agent.context import TaskCancelledError
from embodied_agent.agent.tasks.assembly_position_prior import AssemblyPositionPriorBuilder
from embodied_agent.agent.tasks.assembly_step import (
    AssemblyStepExecutor,
    AssemblyStepFailure,
    PlacementConfirmation,
)
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.agent.workspace import BoardAlignResult
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.colors import to_zh
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.FAILED: "复测异常",
    PlacementConfirmation.INDETERMINATE: "同色不可视觉判定",
}

# 板位姿跟随中止原因 → 播报文案（issue #273/#311）
_ABORT_REASON_TEXT = {
    "misidentification": "托盘候选疑似误识别",
    "unreconstructable": "托盘位姿不可重建",
    "no_prior": "托盘缺少建图先验",
    "persist_failed": "托盘位姿同步失败",
}


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 逐条抓取放置。"""

    name = "task2"

    def __init__(self, ctx):
        super().__init__(ctx)
        self._position_prior = AssemblyPositionPriorBuilder(ctx)
        self._step_executor = AssemblyStepExecutor(ctx)

    async def start(self) -> bool:
        ctx = self.ctx
        motion = self._bind_motion(await ctx.motion.start_task2())
        started = time.monotonic()
        ctx.check_cancel()
        ctx.workspace.reset_game()  # 新一局：清空工作区（已放置/占用/建图先验）

        # 1. 拍任务卡2 + 大模型解析装配指令
        await motion.move_to_task_card_observation()
        await ctx.robot.light(True)
        with image_stage_scope(ctx.vision, TaskImageStage("task_card")):
            image_path = await ctx.vision.capture_task_card()
        await ctx.robot.light(False)
        ctx.check_cancel()

        if not image_path:
            ctx.log("agent", "task2_capture_fail", "任务卡拍照失败")
            await ctx.speech.speak_file(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_card_image("taskcard2", image_path)

        result = await ctx.ai.parse_assembly(image_path)
        ctx.evidence.save_ai_raw("assembly", ctx.ai.model_name, result.raw)
        ctx.check_cancel()

        if not result.success:
            ctx.log("agent", "task2_ai_fail", f"指令解析失败: {result.error}")
            await ctx.speech.speak_file(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_assembly(result.tasks, ctx.ai.model_name, result.raw)

        # 2. 语音复述指令（任务书要求）：create_task 后台并行播报（issue #189）
        # 必须 create_task 而非直接 await：服务端把 speak 的 HTTP 响应押到播报完才返回
        # （speech/pc_service.py 等 playback_done 回执），顺序 await 会让机械臂在整个
        # 复述期间空闲（#180 问题 A 实测 22.6s 空等）。后台播报与建图并行。
        recap = self._build_recap_text(result.tasks)
        ctx.log("agent", "recap", recap)
        recap_task = asyncio.create_task(ctx.speech.speak(recap))

        # 3. 可选：3 点采样建图（CAPTURE_POSITIONS=3），与复述播报并行
        board_alignment = BoardAlignResult.NOOP
        if ctx.config.capture_positions == 3:
            await self._position_prior.build(result.tasks, motion=motion)
            ctx.check_cancel()
            # 板位姿锚点对齐（issue #273/#311）：板在开局前被重摆时，补偿经验先对齐再生产；
            # 纯比对计算（无运动无拍照），可与复述播报并行；裁决归任务二工作区 aggregate。
            # 跟随未接线（board_follow=None）维持旧行为边界：跳过对齐
            if ctx.board_follow is not None:
                board_alignment = await ctx.workspace.align_at_game_start()

        # 复述收口：进单步循环前必须等播报任务结束 + TTS 播完。
        # request_id 单槽不变量（speech/client.py）：收口完成前不得发起下一次 speak，
        # 否则新 speak 覆盖 _tts_request_id，tts.finished 按 id 精确匹配会错位。
        # 本函数之后所有播报（_speak_and_wait 失败路径、结尾 task_done.wav）均在收口
        # 之后触发，天然满足不变量；此处改动时不得把任何 speak 挪到收口之前。
        await recap_task
        await ctx.speech.wait_for_tts_done()
        ctx.check_cancel()
        if board_alignment is BoardAlignResult.FAILED:
            # 锚点比对不可重建：补偿经验与当前板位姿关系不明（收口后播报，守住 speak 单槽不变量）
            await self._speak_and_wait("托盘位姿对齐失败，请检查目标区或重新学习补偿")

        # 4. 逐条执行装配
        total = len(result.tasks)
        done = 0
        skipped = 0
        for task in result.tasks:
            ctx.check_cancel()
            ok = await self._execute_one(task, total, motion=motion)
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
                    {"seq": t.seq, "block_color": t.block_color, "target_color": t.target_color} for t in result.tasks
                ],
            },
        )
        await ctx.speech.speak_file(ctx.asset("task_done.wav"))
        await motion.return_home()
        return True

    # ─── 单条装配指令 ───

    async def _execute_one(self, task: AssemblyTask, total: int, *, motion) -> bool:
        """执行一条装配指令（抓 block_color 放到 target_color）。返回是否成功。"""
        ctx = self.ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        result = await self._step_executor.execute(task, motion=motion)
        if result.failure is AssemblyStepFailure.TRAY_OCCUPIED:
            await self._speak_and_wait(f"{target_color}位置已占用，跳过")
            return False
        if result.failure is AssemblyStepFailure.BLOCK_NOT_FOUND:
            await self._speak_and_wait(f"{block_color}方块缺失，跳过")
            return False
        if result.failure is AssemblyStepFailure.TRAY_NOT_FOUND:
            await self._speak_and_wait(f"{target_color}托盘识别失败，跳过")
            return False
        if result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN:
            # 板位姿跟随裁决中止（issue #273）：不放置不毒化；语音带明确原因，提示人工检查
            reason_text = _ABORT_REASON_TEXT.get(result.abort_reason or "", "托盘位姿不确定")
            await self._speak_and_wait(f"{target_color}{reason_text}，已跳过，请检查目标区")
            return False
        if result.failure is AssemblyStepFailure.PLACEMENT_FAILED:
            ctx.log(
                "agent",
                "place_failed",
                f"{block_color}→{target_color} 异常（{_CONFIRMATION_LOG_TEXT[result.confirmation]}）",
            )
            # 文案点明吸盘（issue #207）：复测异常的最常见物理原因是吸盘未释放
            # （方块被带走、拍到空托盘），原"放置异常，跳过"不区分原因，现场无从排查
            await self._speak_and_wait(f"{block_color}方块放置异常，吸盘可能未释放，请检查")
            return False

        if ctx.gui:
            ctx.gui.push_progress(task.seq, total, f"{block_color}→{target_color}")
        ctx.log(
            "agent",
            "placed",
            f"{block_color}→{target_color} 完成（{_CONFIRMATION_LOG_TEXT[result.confirmation]}）",
        )
        return True

    # ─── 辅助 ───

    async def _speak_and_wait(self, text: str) -> None:
        await self.ctx.speech.speak(text)
        await self.ctx.speech.wait_for_tts_done()

    @staticmethod
    def _build_recap_text(tasks: list[AssemblyTask]) -> str:
        parts = [f"第{i + 1}步，把{t.block_color}方块放到{t.target_color}托盘上" for i, t in enumerate(tasks)]
        return "我将执行以下装配指令：" + "，".join(parts) + "。"


__all__ = ["AssemblyTaskRunner", "TaskCancelledError"]
