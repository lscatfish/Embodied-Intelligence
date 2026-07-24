"""Agent 主控状态机。严格按设计文档编排任务流程。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from embodied_agent.agent.intent import judge_intent
from embodied_agent.agent.state import AgentState
from embodied_agent.ai.client import AIClient
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject
from embodied_agent.vision.vm_client import VmClient


class AgentOrchestrator:
    """Agent 主控。持有所有模块对象，严格按状态机执行任务。"""

    def __init__(
        self,
        config: AppConfig,
        speech,
        vision: VmClient,
        robot: RobotClient,
        ai: AIClient,
        gui=None,
        logger=None,
    ):
        self.config = config
        self.speech = speech
        self.vision = vision
        self.robot = robot
        self.ai = ai
        self.gui = gui
        self.logger = logger
        self.transform = CoordinateTransform(config)

        self.state = AgentState.IDLE
        self.task1_done = False
        self.task2_done = False
        self.placed_blocks: dict[str, str] = {}
        self.tray_positions: dict[str, tuple[float, float]] = {}
        self.current_tasks: list[AssemblyTask] = []

    # ─── 主循环 ───

    async def run(self) -> None:
        """Agent 主循环。事件驱动。"""
        self.speech.on_wakeup(self._on_wakeup)
        self.speech.on_asr_result(self._on_asr)
        self._push_state()
        while True:
            await asyncio.sleep(0.1)

    # ─── 事件处理 ───

    async def _on_wakeup(self) -> None:
        if self.state != AgentState.IDLE:
            return
        self.state = AgentState.WAITING
        self._push_state()
        self._log("agent", "wakeup", "唤醒词检测到，等待语音指令")

    async def _on_asr(self, text: str) -> None:
        self._log("agent", "asr_received", f"识别文本: {text}")
        if self.state != AgentState.WAITING:
            self._log("agent", "asr_ignored", f"当前状态 {self.state.value}，忽略识别结果（需先喊唤醒词）")
            return
        intent = judge_intent(text, self.ai)
        self._log("agent", "intent", f"意图判断: {intent}")

        if intent == "task1":
            await self.speech.speak_file(self._asset("start_task1.wav"))
            await self.speech.wait_for_tts_done()
            await self.execute_task1()
        elif intent == "task2":
            await self.speech.speak_file(self._asset("start_task2.wav"))
            await self.speech.wait_for_tts_done()
            await self.execute_task2()
        elif intent == "stop":
            await self.handle_stop()
        else:
            await self.speech.speak_file(self._asset("not_clear.wav"))
            self.state = AgentState.IDLE
            self._push_state()

    async def handle_text_command(self, text: str) -> None:
        """文字指令入口（语音备用）。允许从 IDLE 或 WAITING 触发。

        语音完全不可用时，文字指令需能直接触发任务，因此 IDLE 状态也接受：
        先切到 WAITING，再走与 ASR 相同的意图判断流程。
        任务执行中 / 异常 / 完成状态下忽略，避免打断正在运行的任务。
        """
        if self.state not in (AgentState.IDLE, AgentState.WAITING):
            self._log("agent", "text_ignored", f"当前状态 {self.state.value}，忽略文字指令")
            return
        if self.state == AgentState.IDLE:
            self.state = AgentState.WAITING
            self._push_state()
        await self._on_asr(text)

    # ─── 任务一：场景识别 ───

    async def execute_task1(self) -> None:
        self.state = AgentState.EXECUTING_TASK1
        self._push_state()
        self._log("agent", "task1_start", "开始执行场景识别")

        try:
            self.robot.go_home()
            self.robot.light_on()
            image_path = self.vision.capture_task_card()
            self.robot.light_off()

            if not image_path:
                await self.speech.speak_file(self._asset("card_failed.wav"))
                await self._recover_to_idle()
                return

            result = self.ai.analyze_scene(image_path)
            if not result.success:
                await self.speech.speak_file(self._asset("card_failed.wav"))
                await self._recover_to_idle()
                return

            self._log("agent", "scene", result.description)
            await self.speech.speak(result.description)
            await self.speech.wait_for_tts_done()

            self.task1_done = True
            await self.speech.speak_file(self._asset("task_done.wav"))
            await self._finish_task()
        except Exception as exc:
            self._log("agent", "task1_error", str(exc))
            await self._recover_to_idle()

    # ─── 任务二：智能装配 ───

    async def execute_task2(self) -> None:
        self.state = AgentState.EXECUTING_TASK2
        self._push_state()
        self._log("agent", "task2_start", "开始执行智能装配")

        try:
            self.robot.light_on()
            image_path = self.vision.capture_task_card()
            self.robot.light_off()

            if not image_path:
                await self.speech.speak_file(self._asset("card_failed.wav"))
                await self._recover_to_idle()
                return

            result = self.ai.parse_assembly(image_path)
            if not result.success:
                await self.speech.speak_file(self._asset("card_failed.wav"))
                await self._recover_to_idle()
                return

            self.current_tasks = result.tasks
            recap = self._build_recap_text(result.tasks)
            self._log("agent", "recap", recap)
            await self.speech.speak(recap)
            await self.speech.wait_for_tts_done()

            for task in result.tasks:
                success = await self._execute_one_pick_place(task)
                if not success:
                    continue

            self.task2_done = True
            self.robot.go_home()
            await self.speech.speak_file(self._asset("task_done.wav"))
            await self._finish_task()
        except Exception as exc:
            self._log("agent", "task2_error", str(exc))
            await self._recover_to_idle()

    async def _execute_one_pick_place(self, task: AssemblyTask) -> bool:
        """执行一条装配指令。"""
        self._log("agent", "pick_place", f"第{task.seq}步: {task.block_color}→{task.target_color}")

        # 检测源区方块
        self.robot.light_on()
        blocks = self.vision.detect_block(task.block_color)
        self.robot.light_off()

        block = self._disambiguate_block(blocks, task.block_color)
        if block is None:
            await self.speech.speak(f"{task.block_color}方块缺失，跳过")
            await self.speech.wait_for_tts_done()
            return False

        # 检测目标托盘
        self.robot.light_on()
        trays = self.vision.detect_tray(task.target_color)
        self.robot.light_off()

        tray = self._disambiguate_tray(trays, task.target_color)
        if tray is None:
            await self.speech.speak(f"{task.target_color}托盘识别失败，跳过")
            await self.speech.wait_for_tts_done()
            return False

        # 坐标转换
        robot_pose = self.robot.get_pose()
        pick_pose = self.transform.compute_pick_target(block, robot_pose)
        place_pose = self.transform.compute_place_target(tray, robot_pose)

        # 运动序列
        safe_z = self.config.safe_height
        desc = self.config.descend_distance

        self.robot.move_joint(pick_pose.x, pick_pose.y, safe_z, pick_pose.qw, pick_pose.qx, pick_pose.qy, pick_pose.qz)
        self.robot.descend(desc)
        self.robot.grip()
        self.robot.ascend(desc)

        self.robot.move_joint(place_pose.x, place_pose.y, safe_z, place_pose.qw, place_pose.qx, place_pose.qy, place_pose.qz)
        self.robot.descend(desc)
        self.robot.release()
        self.robot.ascend(desc)

        # 更新状态
        self.placed_blocks[task.block_color] = task.target_color
        self.tray_positions[task.target_color] = (tray.x, tray.y)
        if self.gui:
            self.gui.push_progress(task.seq, len(self.current_tasks), f"{task.block_color}→{task.target_color}")
        self._log("agent", "placed", f"{task.block_color}→{task.target_color} 完成")
        return True

    # ─── 停止 / 恢复 ───

    async def handle_stop(self) -> None:
        """停止所有工作，机器人复位。"""
        self._log("agent", "stop", "收到停止指令")
        self.robot.stop()
        self.robot.release()
        self.robot.light_off()
        self.robot.go_home()
        await self.speech.speak_file(self._asset("stopped.wav"))
        self.state = AgentState.IDLE
        self._push_state()

    async def _recover_to_idle(self) -> None:
        """异常后恢复到 IDLE。"""
        self.robot.stop()
        self.robot.release()
        self.robot.light_off()
        self.robot.go_home()
        self.state = AgentState.IDLE
        self._push_state()

    async def _finish_task(self) -> None:
        """单任务完成后的判断。"""
        if self.task1_done and self.task2_done:
            await self.speech.speak_file(self._asset("all_done.wav"))
            self.state = AgentState.ALL_DONE
        else:
            self.state = AgentState.IDLE
        self._push_state()

    # ─── 消歧 ───

    def _disambiguate_block(self, objects: list[BlockObject], color: str) -> BlockObject | None:
        """从多个同色物体中选出源区的方块。"""
        if not objects:
            return None
        if len(objects) == 1:
            return objects[0]
        candidates = []
        for obj in objects:
            near_placed = False
            for placed_color, tray_color in self.placed_blocks.items():
                tray_pos = self.tray_positions.get(tray_color)
                if tray_pos and obj.distance_to(VisionObject(x=tray_pos[0], y=tray_pos[1])) < 20.0:
                    near_placed = True
                    break
            if not near_placed:
                candidates.append(obj)
        return candidates[0] if candidates else objects[0]

    def _disambiguate_tray(self, objects: list[TrayObject], color: str) -> TrayObject | None:
        """从多个同色物体中选出真正的托盘色块。"""
        if not objects:
            return None
        if len(objects) == 1:
            return objects[0]
        candidates = []
        for obj in objects:
            near_placed = False
            for placed_color, tray_color in self.placed_blocks.items():
                tray_pos = self.tray_positions.get(tray_color)
                if tray_pos and obj.distance_to(VisionObject(x=tray_pos[0], y=tray_pos[1])) < 20.0:
                    near_placed = True
                    break
            if not near_placed:
                candidates.append(obj)
        return candidates[0] if candidates else objects[0]

    # ─── 辅助 ───

    def _build_recap_text(self, tasks: list[AssemblyTask]) -> str:
        """构建语音复述文本。"""
        parts = [f"第{i + 1}步，把{t.block_color}方块放到{t.target_color}托盘上" for i, t in enumerate(tasks)]
        return "我将执行以下装配指令：" + "，".join(parts) + "。"

    def _asset(self, filename: str) -> str:
        """获取预合成语音文件路径。"""
        return str(Path(self.config.speech_assets_dir) / filename)

    def _push_state(self) -> None:
        """推送状态到 GUI。"""
        if self.gui:
            self.gui.push_state(self.state)

    def _log(self, module: str, action: str, data: str) -> None:
        """记录日志。"""
        if self.logger:
            self.logger.log(module, action, data)
