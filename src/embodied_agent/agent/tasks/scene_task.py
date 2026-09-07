# SPDX-License-Identifier: Apache-2.0
"""任务一：场景识别。"""

from __future__ import annotations

import time

from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope


class SceneRecognitionTask(BaseTask):
    """任务卡1：拍照 → 大模型场景识别 → 语音播报。"""

    name = "task1"

    def __init__(self, ctx: AgentContext, cancel: CancellationGuard):
        super().__init__(ctx)
        self._cancel = cancel

    async def start(self) -> bool:
        ctx = self.ctx
        motion = self._bind_motion(await ctx.motion.start_task1())
        started = time.monotonic()
        self._cancel.checkpoint()

        # 1. 移动到任务一场景拍照位拍照（灯光仅由前端手动控制，程序不自动开关，issue #794）
        await motion.move_to_scene_observation()
        self._cancel.checkpoint()
        with image_stage_scope(ctx.vision, TaskImageStage("task_card")):
            image_path = await ctx.vision.capture_task_card()
        self._cancel.checkpoint()

        if not image_path:
            ctx.log("agent", "task1_capture_fail", "任务卡拍照失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        await ctx.evidence.save_card_image("taskcard1", image_path)

        # 2. 大模型场景识别
        result = await ctx.ai.analyze_scene(image_path)
        await ctx.evidence.save_ai_raw("scene", ctx.ai.model_name, result.raw)
        self._cancel.checkpoint()

        if not result.success:
            ctx.log("agent", "task1_ai_fail", "场景识别失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False

        # 3. 播报识别结果（任务一无后续运动，等播完保持现状语义）
        ctx.log("agent", "scene", result.description)
        await ctx.announcer.announce_and_wait(result.description)
        self._cancel.checkpoint()

        # 4. 完成：回报 + 回原点
        await ctx.evidence.save_report(
            "task1",
            {
                "success": True,
                "duration_s": round(time.monotonic() - started, 2),
                "description": result.description,
            },
        )
        await ctx.announcer.announce_file_and_wait(ctx.asset("task_done.wav"))
        await motion.return_home()
        return True
