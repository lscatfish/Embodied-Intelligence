"""任务二：智能装配。"""

from __future__ import annotations

import asyncio
import math
import time

from embodied_agent.agent.context import TaskCancelledError
from embodied_agent.agent.tasks.assembly_step import (
    AssemblyStepExecutor,
    AssemblyStepFailure,
    PlacementConfirmation,
)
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


_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.FAILED: "复测异常",
    PlacementConfirmation.INDETERMINATE: "同色不可视觉判定",
}

# ─── 建图退化治理（issue #187，诊断 #178/#179/#181）───
# 回退策略是去重而非关闭：站位将来真示教后多点采样自动恢复。
_STATION_DEDUP_M = 0.02  # 站位位姿去重阈值（米）：与本次已到访站位距离小于它则跳过
_SAMPLE_OUTLIER_M = 0.05  # 样本合理性门（米）：偏离 obs 基准样本超过它则拒绝纳入平均


def _accept_samples(samples: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """样本合理性门：以首个（obs 站位）样本为基准，剔除发散样本。

    返回 (accepted, rejected)。诊断依据：未示教采样位拍到同色他物（红托盘当红块）时，
    发散样本会把建图基准拉偏 16~21cm（pack2 实测），有检出即平均是污染源。
    """
    if not samples:
        return [], []
    base = samples[0]
    accepted = [s for s in samples if math.dist(s, base) <= _SAMPLE_OUTLIER_M]
    return accepted, [s for s in samples if math.dist(s, base) > _SAMPLE_OUTLIER_M]


def _pose_distance(a, b) -> float:
    return math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))


def _quat_norm(pose) -> float:
    return (pose.qw**2 + pose.qx**2 + pose.qy**2 + pose.qz**2) ** 0.5


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 逐条抓取放置。"""

    name = "task2"

    def __init__(self, ctx):
        super().__init__(ctx)
        self._step_executor = AssemblyStepExecutor(ctx)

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

        # 2. 语音复述指令（任务书要求）：create_task 后台并行播报（issue #189）
        # 必须 create_task 而非直接 await：服务端把 speak 的 HTTP 响应押到播报完才返回
        # （speech/pc_service.py 等 playback_done 回执），顺序 await 会让机械臂在整个
        # 复述期间空闲（#180 问题 A 实测 22.6s 空等）。后台播报与建图并行。
        recap = self._build_recap_text(result.tasks)
        ctx.log("agent", "recap", recap)
        recap_task = asyncio.create_task(ctx.speech.speak(recap))

        # 3. 可选：3 点采样建图（CAPTURE_POSITIONS=3），与复述播报并行
        if ctx.config.capture_positions == 3:
            await self._initial_mapping(result.tasks)
            ctx.check_cancel()

        # 复述收口：进单步循环前必须等播报任务结束 + TTS 播完。
        # request_id 单槽不变量（speech/client.py）：收口完成前不得发起下一次 speak，
        # 否则新 speak 覆盖 _tts_request_id，tts.finished 按 id 精确匹配会错位。
        # 本函数之后所有播报（_speak_and_wait 失败路径、结尾 task_done.wav）均在收口
        # 之后触发，天然满足不变量；此处改动时不得把任何 speak 挪到收口之前。
        await recap_task
        await ctx.speech.wait_for_tts_done()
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
        result = await self._step_executor.execute(task)
        if result.failure is AssemblyStepFailure.TRAY_OCCUPIED:
            await self._speak_and_wait(f"{target_color}位置已占用，跳过")
            return False
        if result.failure is AssemblyStepFailure.BLOCK_NOT_FOUND:
            await self._speak_and_wait(f"{block_color}方块缺失，跳过")
            return False
        if result.failure is AssemblyStepFailure.TRAY_NOT_FOUND:
            await self._speak_and_wait(f"{target_color}托盘识别失败，跳过")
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

    # ─── 3 点采样建图 ───

    async def _initial_mapping(self, tasks: list[AssemblyTask] | None = None) -> None:
        """3 位置采样源区/目标区颜色，平均基坐标写入 WorldState.mapped。

        站位外循环（issue #208）：每到一个站位只移动一次、拍一张照，同帧识别该区域
        全部待测颜色——移动次数 = 去重后有效站位数（每区 ≤3，两区 ≤6），与颜色数解耦
        （旧结构是颜色外循环：6 色 × 3 站位 × 2 区最多 36 次移动，现场实测约 18 次往返）。
        tasks 给出时按需扫描（B 区只块色、T 区只盘色），否则全 6 色。
        退化治理（issue #187）：位姿无效站位拒往、重复站位去重、发散样本拒入平均——
        回退是去重而非关闭，站位真示教后多点采样自动恢复。
        """
        ctx = self.ctx
        block_colors = {to_zh(t.block_color) for t in tasks} if tasks else set(ZH_TO_EN)
        tray_colors = {to_zh(t.target_color) for t in tasks} if tasks else set(ZH_TO_EN)
        area_colors = {"B": block_colors, "T": tray_colors}
        ctx.log("agent", "mapping_start", "开始 3 点采样建图")
        for area, waypoints in _SAMPLE_POSITIONS.items():
            colors = [c for c in ZH_TO_EN if c in area_colors[area]]
            if not colors:
                continue  # 按需扫描：该区域无待测色则一次都不移动（与旧结构一致）
            samples: dict[str, list[tuple[float, float]]] = {c: [] for c in colors}
            visited: list = []  # 已到访站位（位姿去重）：站位外循环下去重天然按站位生效（语义同旧"每色重置"）
            for wp in waypoints:
                ctx.check_cancel()
                target = ctx.robot.waypoint_pose(wp)
                if target is None or _quat_norm(target) < 0.5:
                    ctx.log("agent", "mapping_skip_invalid", f"站位 {wp} 位姿无效（未示教占位），跳过")
                    continue
                if any(_pose_distance(target, v) < _STATION_DEDUP_M for v in visited):
                    ctx.log("agent", "mapping_skip_dup", f"站位 {wp} 与已到访站位重复，去重跳过")
                    continue
                await self._goto_obs(wp)
                visited.append(target)
                pose = await ctx.robot.get_pose()
                calib_wp = _CALIB_OWNER.get(wp, wp)
                # 一图多色（issue #208）：OpenCV 后端同帧识别全部待测色；VM 后端协议
                # 一次请求一个色（裸颜色命令即触发拍照），逐色检测、行为不变
                if area == "B":
                    found = await ctx.vision.detect_blocks_multi(colors, pose, waypoint=calib_wp)
                else:
                    found = await ctx.vision.detect_trays_multi(colors, pose, waypoint=calib_wp)
                for color_zh in colors:
                    objs = found.get(color_zh) or []
                    if objs:
                        samples[color_zh].append(ctx.vision.base_position(objs[0]))
            for color_zh in colors:
                accepted, rejected = _accept_samples(samples[color_zh])
                if rejected:
                    ctx.log(
                        "agent",
                        "mapping_sample_rejected",
                        f"{area}_{color_zh} 拒绝 {len(rejected)} 个发散样本（疑似拍到区域外同色物体）",
                    )
                if accepted:
                    avg = (
                        sum(s[0] for s in accepted) / len(accepted),
                        sum(s[1] for s in accepted) / len(accepted),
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
