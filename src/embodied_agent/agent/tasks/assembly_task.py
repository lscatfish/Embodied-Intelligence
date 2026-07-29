"""任务二：智能装配。"""

from __future__ import annotations

import time
from enum import Enum

from embodied_agent.agent.context import TaskCancelledError
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.colors import ZH_TO_EN, to_zh

# 3 点采样位（CAPTURE_POSITIONS=3 时使用）
_SAMPLE_POSITIONS = {
    "B": ["source_area_obs", "source_area_left", "source_area_right"],
    "T": ["target_area_obs", "target_area_left", "target_area_right"],
}

# 采样位 → 主观察位（标定层挂在主观察位下，采样位只是不同站位，复用同一 homography）
_CALIB_OWNER = {
    "source_area_left": "source_area_obs",
    "source_area_right": "source_area_obs",
    "target_area_left": "target_area_obs",
    "target_area_right": "target_area_obs",
}


class PlacementConfirmation(Enum):
    """单条装配的放置确认结果。"""

    CONFIRMED = "confirmed"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"


_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.FAILED: "复测异常",
    PlacementConfirmation.INDETERMINATE: "同色不可视觉判定",
}


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 逐条抓取放置。"""

    name = "task2"

    async def start(self) -> bool:
        ctx = self.ctx
        started = time.monotonic()
        ctx.check_cancel()
        ctx.world.reset()  # 新一局：清空已放置状态

        # 1. 拍任务卡2 + 大模型解析装配指令
        await self._goto_obs("task_card_obs")
        await ctx.robot.light(True)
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

        # 2. 语音复述指令（任务书要求）
        recap = self._build_recap_text(result.tasks)
        ctx.log("agent", "recap", recap)
        await ctx.speech.speak(recap)
        await ctx.speech.wait_for_tts_done()
        ctx.check_cancel()

        # 3. 可选：3 点采样建图（CAPTURE_POSITIONS=3）
        if ctx.config.capture_positions == 3:
            await self._initial_mapping()
            ctx.check_cancel()

        # 4. 逐条执行装配
        total = len(result.tasks)
        done = 0
        skipped = 0
        for task in result.tasks:
            ctx.check_cancel()
            ok = await self._execute_one(task, total)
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
        await ctx.robot.go_home()
        return True

    # ─── 单条装配指令 ───

    async def _execute_one(self, task: AssemblyTask, total: int) -> bool:
        """执行一条装配指令（抓 block_color 放到 target_color）。返回是否成功。"""
        ctx = self.ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        ctx.log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        # 占用检查（状态表：自己放过的托盘一定知道）
        if ctx.world.is_occupied(target_color):
            await self._speak_and_wait(f"{target_color}位置已占用，跳过")
            return False

        # 1. 源区定位方块（每次重新检测：裁判可能二次调整位置）
        await self._goto_obs("source_area_obs")
        await ctx.robot.light(True)
        pose = await ctx.robot.get_pose()
        block = await ctx.vision.find_block(block_color, pose, waypoint="source_area_obs")
        await ctx.robot.light(False)
        ctx.check_cancel()

        if block is None:
            await self._speak_and_wait(f"{block_color}方块缺失，跳过")
            return False

        # 2. 目标区定位托盘
        await self._goto_obs("target_area_obs")
        await ctx.robot.light(True)
        pose = await ctx.robot.get_pose()
        tray = await ctx.vision.find_tray(target_color, pose, waypoint="target_area_obs")
        await ctx.robot.light(False)
        ctx.check_cancel()

        if tray is None:
            await self._speak_and_wait(f"{target_color}托盘识别失败，跳过")
            return False

        # 3. 抓取 → 放置（坐标解算 = 物体对象的方法）
        await ctx.robot.pick_at(block.to_pick_target())
        ctx.check_cancel()
        await ctx.robot.place_at(tray.to_place_target())
        ctx.check_cancel()

        # 4. 放置后复测：异色可用托盘色消失确认；同色仅凭颜色不可判定
        if block_color == target_color:
            confirmation = PlacementConfirmation.INDETERMINATE
        else:
            await self._goto_obs("target_area_obs")
            pose = await ctx.robot.get_pose()
            placed_ok = await ctx.vision.confirm_placed(target_color, pose, waypoint="target_area_obs")
            confirmation = PlacementConfirmation.CONFIRMED if placed_ok else PlacementConfirmation.FAILED

        # 5. 更新已放置状态（基坐标）
        ctx.world.mark_placed(block, tray, ctx.vision.base_position(tray))
        if confirmation is PlacementConfirmation.FAILED:
            ctx.log(
                "agent", "place_failed", f"{block_color}→{target_color} 异常（{_CONFIRMATION_LOG_TEXT[confirmation]}）"
            )
            await self._speak_and_wait(f"{block_color}方块放置异常，跳过")
            return False

        if ctx.gui:
            ctx.gui.push_progress(task.seq, total, f"{block_color}→{target_color}")
        ctx.log("agent", "placed", f"{block_color}→{target_color} 完成（{_CONFIRMATION_LOG_TEXT[confirmation]}）")
        return True

    # ─── 3 点采样建图 ───

    async def _initial_mapping(self) -> None:
        """3 位置采样源区/目标区所有颜色，平均基坐标写入 WorldState.mapped。"""
        ctx = self.ctx
        ctx.log("agent", "mapping_start", "开始 3 点采样建图")
        for area, waypoints in _SAMPLE_POSITIONS.items():
            for color_zh in ZH_TO_EN:
                samples: list[tuple[float, float]] = []
                for wp in waypoints:
                    ctx.check_cancel()
                    await self._goto_obs(wp)
                    pose = await ctx.robot.get_pose()
                    calib_wp = _CALIB_OWNER.get(wp, wp)
                    if area == "B":
                        objs = await ctx.vision.detect_blocks(color_zh, pose, waypoint=calib_wp)
                    else:
                        objs = await ctx.vision.detect_trays(color_zh, pose, waypoint=calib_wp)
                    if objs:
                        samples.append(ctx.vision.base_position(objs[0]))
                if samples:
                    avg = (
                        sum(s[0] for s in samples) / len(samples),
                        sum(s[1] for s in samples) / len(samples),
                    )
                    ctx.world.set_mapped(f"{area}_{color_zh}", avg)
        ctx.log("agent", "mapping_done", f"建图完成，{len(ctx.world.mapped)} 个基准位置")

    # ─── 辅助 ───

    async def _speak_and_wait(self, text: str) -> None:
        await self.ctx.speech.speak(text)
        await self.ctx.speech.wait_for_tts_done()

    @staticmethod
    def _build_recap_text(tasks: list[AssemblyTask]) -> str:
        parts = [f"第{i + 1}步，把{t.block_color}方块放到{t.target_color}托盘上" for i, t in enumerate(tasks)]
        return "我将执行以下装配指令：" + "，".join(parts) + "。"


__all__ = ["AssemblyTaskRunner", "TaskCancelledError"]
