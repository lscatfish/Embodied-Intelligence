"""Agent 主控状态机。

职责边界（刻意做薄）：
- 状态机（IDLE/WAITING/EXECUTING/ERROR/ALL_DONE）
- 事件分发：语音文字 → AI 意图 → 构造任务对象 → 后台启动
- 停止：取消当前任务 + 机器人复位 + 回 IDLE

任务流程本体在任务对象里（agent/tasks/），服务对象在 robot/vision/ai/speech 各自包内。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from embodied_agent.agent.context import AgentContext, TaskCancelledError
from embodied_agent.agent.intent import fuzzy_match, judge_intent
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import AssemblyTaskRunner, BaseTask, SceneRecognitionTask
from embodied_agent.agent.tasks.color_recognition_debug import (
    ColorRecognitionDebugSession,
    DebugSessionError,
    DebugSessionState,
)
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.robot.operation_gate import RobotOperationBusyError

_EXECUTING_STATES = {
    AgentState.EXECUTING_TASK1,
    AgentState.EXECUTING_TASK2,
    AgentState.EXECUTING_DEBUG,
}


class AgentOrchestrator:
    """Agent 主控。事件驱动，任务执行为可取消的 asyncio.Task。"""

    def __init__(self, ctx: AgentContext):
        self.ctx = ctx
        self.state = AgentState.IDLE
        self.task1_done = False
        self.task2_done = False
        self._current_task: asyncio.Task | None = None
        self._active_task: BaseTask | None = None
        self._event_lock = asyncio.Lock()  # 状态校验/迁移的短锁（不得跨大模型/播报持有）
        self._intent_busy = False  # 意图判断进行中（防重入；不阻塞停止路径）
        self._debug_precheck_busy = False
        self._color_debug_session = ColorRecognitionDebugSession(ctx)
        self._external_operation_busy: Callable[[], bool] = lambda: False
        self._external_operation_cancel: Callable[[], Awaitable[object]] | None = None

    def set_external_operation_guard(
        self,
        *,
        is_busy: Callable[[], bool],
        cancel: Callable[[], Awaitable[object]],
    ) -> None:
        """接入共享机械臂的外部服务会话，阻止与正式任务并发下发命令。"""
        self._external_operation_busy = is_busy
        self._external_operation_cancel = cancel

    # ─── 主循环 ───

    async def run(self) -> None:
        """注册语音事件回调后常驻。事件驱动，无轮询逻辑。"""
        self.ctx.speech.on_wakeup(self._on_wakeup)
        self.ctx.speech.on_asr_result(self._on_asr)
        self._push_state()
        while True:
            await asyncio.sleep(3600)

    # ─── 事件处理 ───

    async def _on_wakeup(self) -> None:
        async with self._event_lock:
            if self._external_operation_busy():
                self._log("agent", "wakeup_ignored", "放置校正会话占用机械臂，忽略唤醒")
                return
            if self._debug_precheck_busy or self._debug_session_active():
                return
            if self.state == AgentState.ALL_DONE:
                # 一轮完成后唤醒 = 开新一轮：复位完成标记与已放置状态
                self._reset_round()
                self._log("agent", "round_reset", "ALL_DONE 后唤醒：开新一轮（完成标记与放置状态已复位）")
            elif self.state != AgentState.IDLE:
                return
            self.state = AgentState.WAITING
            self._push_state()
            self._log("agent", "wakeup", "唤醒词检测到，等待语音指令")

    def _reset_round(self) -> None:
        """复位一轮状态：完成标记 + 已放置记录（机器人动作由各流程自行负责）。"""
        self.task1_done = False
        self.task2_done = False
        self.ctx.world.reset()

    async def _on_asr(self, text: str) -> None:
        self._log("agent", "asr_received", f"识别文本: {text}")
        if self._external_operation_busy():
            fuzzy = fuzzy_match(text)
            if fuzzy == "stop" and self._external_operation_cancel is not None:
                await self._external_operation_cancel()
            else:
                self._log("agent", "asr_ignored", "放置校正会话占用机械臂，忽略普通任务指令")
            return

        # 任务执行中：只响应"停止/复位"（fuzzy 快速匹配，不走大模型）
        if self.state in _EXECUTING_STATES:
            fuzzy = fuzzy_match(text)
            if fuzzy == "stop":
                await self.handle_stop()
            elif fuzzy == "reset":
                await self.handle_reset()
            else:
                self._log("agent", "asr_ignored", "任务执行中，忽略非停止/复位指令")
            return

        if self.state != AgentState.WAITING:
            self._log("agent", "asr_ignored", f"当前状态 {self.state.value}，忽略识别结果（需先喊唤醒词）")
            return

        # 意图判断与播报不持锁（可能耗时数十秒），用 busy 标志防重入，停止路径始终可达
        if self._intent_busy:
            self._log("agent", "asr_ignored", "上一条指令仍在判断中，忽略")
            return
        self._intent_busy = True
        try:
            intent = await judge_intent(text, self.ctx.ai)
            self._log("agent", "intent", f"意图判断: {intent}")

            if intent == "stop":
                await self.handle_stop()
                return

            if intent == "reset":
                await self.handle_reset()
                return

            if self.state != AgentState.WAITING:
                # 判断期间被停止/状态变更，放弃启动
                self._log("agent", "intent_aborted", f"状态已变为 {self.state.value}，放弃启动任务")
                return

            if intent == "task1":
                await self._speak_asset("start_task1.wav")
                if self.state == AgentState.WAITING:
                    self._start_task(SceneRecognitionTask(self.ctx), AgentState.EXECUTING_TASK1)
            elif intent == "task2":
                await self._speak_asset("start_task2.wav")
                if self.state == AgentState.WAITING:
                    self._start_task(AssemblyTaskRunner(self.ctx), AgentState.EXECUTING_TASK2)
            else:
                await self._speak_asset("not_clear.wav")
                if self.state == AgentState.WAITING:
                    self.state = AgentState.IDLE
                    self._push_state()
        finally:
            self._intent_busy = False

    async def handle_text_command(self, text: str) -> None:
        """文字指令入口（语音备用）。IDLE 状态也接受（先切 WAITING 再走同一流程）。"""
        if self._external_operation_busy():
            fuzzy = fuzzy_match(text)
            if fuzzy == "stop" and self._external_operation_cancel is not None:
                await self._external_operation_cancel()
            else:
                self._log("agent", "text_ignored", "放置校正会话占用机械臂，忽略普通任务指令")
            return
        async with self._event_lock:
            if self.state in _EXECUTING_STATES:
                fuzzy = fuzzy_match(text)
                if fuzzy == "stop":
                    await self._handle_stop_locked()
                elif fuzzy == "reset":
                    self._log("agent", "reset", "收到复位指令")
                    task = self._active_task
                    await self._cancel_current_task()
                    await self._reset_after_agent_event(task)
                    self._active_task = None
                    self._reset_round()
                    self.state = AgentState.IDLE
                    self._push_state()
                else:
                    self._log("agent", "text_ignored", "任务执行中，忽略非停止/复位文字指令")
                return
            if self._debug_precheck_busy or self._debug_session_active():
                self._log("agent", "text_ignored", "颜色识别调试会话进行中，忽略普通任务指令")
                return
            if self.state == AgentState.ALL_DONE:
                self._reset_round()  # 与唤醒一致：完成后开新一轮
            if self.state == AgentState.IDLE:
                self.state = AgentState.WAITING
                self._push_state()
            if self.state != AgentState.WAITING:
                self._log("agent", "text_ignored", f"当前状态 {self.state.value}，忽略文字指令")
                return
        # 走与 ASR 相同的意图判断流程（此时状态已是 WAITING）
        await self._on_asr(text)

    async def handle_stop(self) -> None:
        """外部停止入口（GUI 中止按钮）。"""
        if self._external_operation_busy() and self._external_operation_cancel is not None:
            await self._external_operation_cancel()
            return
        async with self._event_lock:
            await self._handle_stop_locked()

    async def handle_reset(self) -> None:
        """语音复位入口：停止当前工作 + 机器人复位 + 一轮状态复位 + 回报。"""
        if self._external_operation_busy() and self._external_operation_cancel is not None:
            await self._external_operation_cancel()
            return
        async with self._event_lock:
            if self._external_operation_busy():
                raise DebugSessionError("task_busy", "放置校正会话正在占用机械臂")
            self._log("agent", "reset", "收到复位指令")
            task = self._active_task
            await self._cancel_current_task()
            await self._reset_after_agent_event(task)  # 未连接时自动跳过
            self._active_task = None
            self._reset_round()
            await self.ctx.speech.speak("已复位，可以重新开始")
            self.state = AgentState.IDLE
            self._push_state()

    # ─── 实验性颜色识别调试（仅 Web） ───

    def get_color_recognition_debug_session(self) -> dict:
        return self._color_debug_session.snapshot()

    async def create_color_recognition_debug_session(
        self,
        steps: list[dict],
        *,
        scene_reset_confirmed: bool,
    ) -> dict:
        async with self._event_lock:
            if self._external_operation_busy():
                raise DebugSessionError("task_busy", "放置校正会话正在占用机械臂")
            if self.state is not AgentState.IDLE or self._intent_busy or self._debug_precheck_busy:
                raise DebugSessionError("task_busy", "Agent 正在执行其他工作")
            self._debug_precheck_busy = True
        try:
            tasks = [
                AssemblyTask(
                    seq=index,
                    block_color=step["block_color"],
                    target_color=step["target_color"],
                )
                for index, step in enumerate(steps, start=1)
            ]
            return await self._color_debug_session.create(
                tasks,
                scene_reset_confirmed=scene_reset_confirmed,
            )
        finally:
            self._debug_precheck_busy = False

    async def run_next_color_recognition_debug_step(self) -> dict:
        async with self._event_lock:
            if self._external_operation_busy():
                raise DebugSessionError("task_busy", "放置校正会话正在占用机械臂")
            if self.state is not AgentState.IDLE or self._intent_busy or self._debug_precheck_busy:
                raise DebugSessionError("task_busy", "Agent 正在执行其他工作")
            task = self._color_debug_session.build_next_task()
            self._start_task(task, AgentState.EXECUTING_DEBUG)
            running = self._current_task
        if running is not None:
            await running
        return self._color_debug_session.snapshot()

    async def reset_color_recognition_debug_session(self) -> dict:
        """复位 ready 态调试会话（issue #131）：清空会话数据，回到可重新创建的初始态。"""
        async with self._event_lock:
            if self.state is not AgentState.IDLE or self._intent_busy or self._debug_precheck_busy:
                raise DebugSessionError("task_busy", "Agent 正在执行其他工作")
            self._color_debug_session.reset()
            return self._color_debug_session.snapshot()

    # ─── 任务生命周期 ───

    def _start_task(self, task: BaseTask, executing_state: AgentState) -> None:
        """后台启动任务对象。"""
        gate = getattr(self.ctx.gui, "robot_operation_gate", None) if self.ctx.gui is not None else None
        try:
            if gate is not None:
                gate.acquire("agent")
        except RobotOperationBusyError as exc:
            self.state = AgentState.IDLE
            self._push_state()
            self._log("agent", "robot_operation_busy", str(exc))
            return
        self.ctx.cancel.begin_task()
        self.state = executing_state
        self._push_state()
        self._log("agent", f"{task.name}_start", f"开始执行{task.name}")
        self._active_task = task
        self._current_task = asyncio.create_task(self._run_task(task))
        if gate is not None:
            self._current_task.add_done_callback(lambda _task: gate.release("agent"))

    async def _run_task(self, task: BaseTask) -> None:
        """任务执行包装：成功标记完成；取消静默；异常复位。"""
        try:
            success = await task.start()
        except (TaskCancelledError, asyncio.CancelledError):
            self._log("agent", f"{task.name}_cancelled", "任务被停止")
            return  # handle_stop 负责复位与状态
        except Exception as exc:  # noqa: BLE001 - 未预期错误 → 复位回 IDLE
            self._log("agent", f"{task.name}_error", str(exc))
            # 异常路径必须有语音反馈（issue #206）：否则用户视角是"灵异卡死"
            try:
                await self.ctx.speech.speak("任务执行出错，已复位")
            except Exception as speak_exc:  # noqa: BLE001 - 播报失败不得阻塞复位
                self._log("agent", f"{task.name}_error_speak_failed", str(speak_exc))
            await self._recover_to_idle(task)
            return

        if success:
            if task.name == "task1":
                self.task1_done = True
            elif task.name == "task2":
                self.task2_done = True
            if task.name == "color_recognition_debug":
                self._current_task = None
                self._active_task = None
                self.state = AgentState.IDLE
                self._push_state()
            else:
                await self._finish_task()
        else:
            await self._recover_to_idle(task)

    async def _cancel_current_task(self) -> None:
        """取消当前任务（cooperative flag + preemptive task.cancel）并结束取消域（需在 _event_lock 内调用）。"""
        if self._current_task is not None and not self._current_task.done():
            self.ctx.cancel.request_cancel()
            self._current_task.cancel()
            try:
                await self._current_task
            except asyncio.CancelledError:
                pass
        self._current_task = None
        self.ctx.cancel.end_task()

    async def _handle_stop_locked(self) -> None:
        """停止所有工作，机器人复位（需在 _event_lock 内调用）。"""
        self._log("agent", "stop", "收到停止指令")
        if self._color_debug_session.state is DebugSessionState.READY:
            self._color_debug_session.cancel()
        task = self._active_task
        await self._cancel_current_task()
        # 打断在途播报（issue #189）：复述改为 create_task 后台并行后，任务取消时
        # 服务端可能仍在播报（如建图途中喊停止），必须在 stopped.wav 前掐断，
        # 否则两段音频叠播
        await self.ctx.speech.cancel_speak()
        await self._reset_after_agent_event(task)  # 未连接时自动跳过
        self._active_task = None
        await self._speak_asset("stopped.wav")
        self.state = AgentState.IDLE
        self._push_state()

    async def _recover_to_idle(self, task: BaseTask) -> None:
        """异常/失败后恢复到 IDLE。"""
        self._current_task = None
        self.ctx.cancel.end_task()
        await self._reset_after_agent_event(task)
        self._active_task = None
        self.state = AgentState.IDLE
        self._push_state()

    async def _finish_task(self) -> None:
        """单任务完成后的判断。"""
        self._current_task = None
        self._active_task = None
        if self.task1_done and self.task2_done:
            await self._speak_asset("all_done.wav")
            self.state = AgentState.ALL_DONE
        else:
            self.state = AgentState.IDLE
        self._push_state()

    # ─── 辅助 ───

    async def _speak_asset(self, filename: str) -> None:
        """播报预合成语音并等待播完。语音离线时立即返回（不阻塞主流程）。"""
        await self.ctx.speech.speak_file(self.ctx.asset(filename))
        await self.ctx.speech.wait_for_tts_done()

    async def _reset_after_agent_event(self, task: BaseTask | None) -> None:
        recovery = task.recovery_motion if task is not None else None
        if recovery is None:
            recovery = await self.ctx.motion.recovery()
        await recovery.reset_after_agent_event()

    def _push_state(self) -> None:
        if self.ctx.gui:
            self.ctx.gui.push_state(self.state)

    def _log(self, module: str, action: str, data: str) -> None:
        self.ctx.log(module, action, data)

    def _debug_session_active(self) -> bool:
        return self._color_debug_session.state in {DebugSessionState.READY, DebugSessionState.RUNNING}

    # ─── 配置热更新 ───

    async def apply_config(self, changed_keys: set[str]) -> list[str]:
        """把 config 最新值热更新到各服务对象（Web 保存配置后调用）。

        标量参数（AI/速度/偏移等）立即生效；连接参数（host/port/url）变了自动重连；
        结构性参数（web/日志端口）无法热更新，返回字段名提示需重启。
        """
        ctx = self.ctx
        cfg = ctx.config
        restart: list[str] = []

        ctx.ai.apply_config(
            base_url=cfg.ai_base_url,
            model=cfg.ai_model,
            max_tokens=cfg.ai_max_tokens,
            temperature=cfg.ai_temperature,
            timeout_s=cfg.ai_timeout_s,
            api_key=cfg.ai_api_key,
        )
        await ctx.speech.apply_config(cfg.speech_url)
        await ctx.vision.apply_config(
            host=cfg.vision_host,
            port=cfg.vision_port,
            timeout=cfg.vision_timeout,
            image_dir=cfg.image_dir,
        )
        await ctx.robot.apply_config(host=cfg.robot_host, port=cfg.robot_port)
        restart.extend(k for k in ("web_port", "log_ingest_port", "vision_backend") if k in changed_keys)
        return restart
