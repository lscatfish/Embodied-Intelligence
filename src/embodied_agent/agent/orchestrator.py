# SPDX-License-Identifier: Apache-2.0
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
from embodied_agent.agent.registry import TASK_SPECS, TASK_SPECS_BY_NAME, task2_factory
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import BaseTask
from embodied_agent.agent.tasks.base import HaltRequired
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.robot.motion_hub import MotionBusyError

# 执行中状态集由任务注册表派生（issue #398）：加任务不再动这里
_EXECUTING_STATES = frozenset(spec.executing_state for spec in TASK_SPECS)


class AgentOrchestrator:
    """Agent 主控。事件驱动，任务执行为可取消的 asyncio.Task。"""

    def __init__(self, ctx: AgentContext):
        self.ctx = ctx
        self.state = AgentState.IDLE
        self._done: set[str] = set()  # 本轮已完成任务的注册表 name（issue #398）
        self._current_task: asyncio.Task | None = None
        self._active_task: BaseTask | None = None
        self._event_lock = asyncio.Lock()  # 状态校验/迁移的短锁（不得跨大模型/播报持有）
        self._intent_busy = False  # 意图判断进行中（防重入；不阻塞停止路径）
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

    @property
    def current_task(self) -> asyncio.Task | None:
        """当前运行中的任务 asyncio.Task（只读观测，外部禁止 cancel；取消须经 handle_stop）。"""
        return self._current_task

    @property
    def completed_tasks(self) -> frozenset[str]:
        """本轮已完成任务的注册表 name 实时快照（只读，不缓存）。"""
        return frozenset(self._done)

    def mark_task_done(self, name: str) -> None:
        """登记一个任务完成（测试/运维观测辅助；生产路径仅 _run_task 调用）。"""
        self._done.add(name)

    # ─── 主循环 ───

    async def run(self) -> None:
        """注册语音事件回调后常驻。事件驱动，无轮询逻辑。"""
        self.ctx.speech.on_wakeup(self._on_wakeup)
        self.ctx.speech.on_asr_result(self._on_asr)
        self.ctx.speech.on_asr_failed(self._on_asr_failed)
        self._push_state()
        while True:
            await asyncio.sleep(3600)

    # ─── 事件处理 ───

    async def _on_wakeup(self) -> None:
        async with self._event_lock:
            if self._external_operation_busy():
                self._log("agent", "wakeup_ignored", "放置校正会话占用机械臂，忽略唤醒")
                return
            if self.state == AgentState.ALL_DONE:
                # 一轮完成后唤醒 = 开新一轮：复位完成标记与已放置状态
                self._reset_round()
                self._log("agent", "round_reset", "ALL_DONE 后唤醒：开新一轮（完成标记与放置状态已复位）")
            elif self.state != AgentState.IDLE:
                if self.state in _EXECUTING_STATES:
                    # 任务执行中唤醒（issue #340）：服务端 cancel_on_wakeup 掐在途播报的
                    # agent 侧镜像——清未播队列，防止排队的预告句在唤醒后继续发声
                    await self.ctx.announcer.cancel()
                return
            self.state = AgentState.WAITING
            self._push_state()
            self._log("agent", "wakeup", "唤醒词检测到，等待语音指令")

    def _reset_round(self) -> None:
        """复位一轮状态：完成标记 + 已放置记录（机器人动作由各流程自行负责）。"""
        self._done.clear()
        self.ctx.workspace.reset_game()

    async def _on_asr(self, text: str) -> None:
        self._log("agent", "asr_received", f"识别文本: {text}")
        if self._external_operation_busy():
            fuzzy = fuzzy_match(text)
            if fuzzy == "stop" and self._external_operation_cancel is not None:
                await self._external_operation_cancel()
            else:
                self._log("agent", "asr_ignored", "放置校正会话占用机械臂，忽略普通任务指令")
            return

        # ERROR 停留（工包 F，issue #1815）：语音通道与文字/GUI 同开复位——复位是
        # ERROR 的主要出路（播报正提示「请检查后执行复位」，说了复位被忽略会困惑）；
        # stop 受理但保持停留（重复 stop 不清闩），其余指令提示先行复位
        if self.state is AgentState.ERROR:
            fuzzy = fuzzy_match(text)
            if fuzzy == "reset":
                await self.handle_reset()
            elif fuzzy == "stop":
                await self.handle_stop()
            else:
                self._log("agent", "asr_ignored", "任务异常停止中，须先执行复位", level="error")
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

            spec = TASK_SPECS_BY_NAME.get(intent)
            if spec is not None:
                await self._speak_asset(spec.start_asset)
                if self.state == AgentState.WAITING:
                    self._start_task(spec.factory(self.ctx), spec.executing_state)
            else:
                await self._speak_asset("not_clear.wav")
                if self.state == AgentState.WAITING:
                    self.state = AgentState.IDLE
                    self._push_state()
        finally:
            self._intent_busy = False

    async def _on_asr_failed(self, payload: dict) -> None:
        """ASR 引擎失败事件（服务端初始化失败/识别器未加载，issue #1058）。

        与正常空识别（asr.final 空串）不同：不触发空意图 LLM 调用与「没听清」播报，
        只留 error 级日志（error 永不抑制必推送 GUI log.entry）并复位回 IDLE，
        提示改用文字指令通道（handle_text_command 与语音同流程）。
        """
        code = payload.get("error_code") or "UNKNOWN"
        msg = payload.get("message") or "ASR engine unavailable"
        self._log("agent", "asr_failed", f"语音识别引擎不可用（{code}）：{msg}，可改用文字指令通道", level="error")
        if self.state == AgentState.WAITING:
            async with self._event_lock:
                if self.state == AgentState.WAITING:
                    self.state = AgentState.IDLE
                    self._push_state()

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
                    await self._handle_reset_locked(announce=False)
                else:
                    self._log("agent", "text_ignored", "任务执行中，忽略非停止/复位文字指令")
                return
            if self.state is AgentState.ERROR:
                # ERROR 停留（工包 F）：文字通道是手动复位入口；任务/其他指令一律
                # 拒绝（重连或重复停止都不自动继续旧步骤），提示先行复位
                fuzzy = fuzzy_match(text)
                if fuzzy == "reset":
                    await self._handle_reset_locked(announce=False)
                else:
                    self._log("agent", "text_ignored", "任务异常停止中，须先执行复位才可继续", level="error")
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

    async def handle_direct_task(self, steps: list[AssemblyTask]) -> None:
        """注入式命令入口（用户裁决 2026-09-30）：任务清单直给、零 AI/语音。

        与文字通道同款闸（占用机械臂/执行中/ERROR 停留一律拒绝，ALL_DONE 开
        新一轮），但意图精确为 task2、清单来自调用方（GUI ``POST /api/task/direct``，
        赛前调试与黑盒验证共用）——runner 跳过任务卡拍照与 AI 解析直接执行。
        """
        if self._external_operation_busy():
            self._log("agent", "direct_ignored", "放置校正会话占用机械臂，忽略直注任务")
            return
        async with self._event_lock:
            if self.state in _EXECUTING_STATES:
                self._log("agent", "direct_ignored", "任务执行中，忽略直注任务")
                return
            if self.state is AgentState.ERROR:
                self._log("agent", "direct_ignored", "任务异常停止中，须先执行复位才可继续", level="error")
                return
            if self.state == AgentState.ALL_DONE:
                # 一轮完成后直注 = 开新一轮（复位语义与唤醒同款，issue #340 轮转）
                self._reset_round()
                self.state = AgentState.IDLE
            if self.state == AgentState.IDLE:
                self.state = AgentState.WAITING
                self._push_state()
            if self.state != AgentState.WAITING:
                self._log("agent", "direct_ignored", f"当前状态 {self.state.value}，忽略直注任务")
                return
            spec = TASK_SPECS_BY_NAME["task2"]
            await self._speak_asset(spec.start_asset)
            if self.state == AgentState.WAITING:
                self._start_task(task2_factory(self.ctx, preset_steps=steps), spec.executing_state)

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
            await self._handle_reset_locked(announce=True)

    # ─── 任务生命周期 ───

    def _start_task(self, task: BaseTask, executing_state: AgentState) -> None:
        """后台启动任务对象。"""
        hub = self.ctx.gui.motion_hub if self.ctx.gui is not None else None
        try:
            if hub is not None:
                hub.activate("agent")
        except MotionBusyError as exc:
            self.state = AgentState.IDLE
            self._push_state()
            self._log("agent", "robot_operation_busy", str(exc))
            return
        self.ctx.cancel.begin_task()
        if self.ctx.gui is not None:
            self.ctx.gui.begin_task_image_session(task.name)
        self.state = executing_state
        self._push_state()
        self._log("agent", f"{task.name}_start", f"开始执行{task.name}")
        self._active_task = task
        self._current_task = asyncio.create_task(self._run_task(task))
        if hub is not None:
            self._current_task.add_done_callback(self._on_task_done)

    def _on_task_done(self, _task: asyncio.Task) -> None:
        """任务协程收尾：释放 agent 的运动枢纽占用（工包 F）。

        ERROR 停留例外：Agent 须保持持有 hub（闩锁），其他运动模块不得在
        机械臂状态待人工处置时自动抢占。
        """
        hub = self.ctx.gui.motion_hub if self.ctx.gui is not None else None
        if hub is None:
            return
        if self.state is AgentState.ERROR:
            return
        hub.deactivate("agent")

    async def _run_task(self, task: BaseTask) -> None:
        """任务执行包装：成功标记完成；取消静默；异常复位；halt 进 ERROR 停留。"""
        try:
            success = await task.start()
        except (TaskCancelledError, asyncio.CancelledError):
            self._log("agent", f"{task.name}_cancelled", "任务被停止")
            return  # handle_stop 负责复位与状态
        except HaltRequired as exc:
            # ERROR 停留（工包 F，issue #1815）：物理状态不允许无持块自动收尾
            # （吸盘可能仍持有物块/去向不明）——不自动复位、不播"已复位"、
            # 不标记任务完成；捕获顺序在通用 Exception 之前
            self._log("agent", f"{task.name}_halted", f"第{exc.step}步 phase={exc.phase}: {exc}", level="error")
            await self._announce_and_halt(task, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 未预期错误 → 复位回 IDLE
            self._log("agent", f"{task.name}_error", str(exc))
            if not task.automatic_recovery_allowed:
                # 持块/在途异常（工包 F）：自动释放/回原点会在未知位置松开吸盘，
                # 与 HaltRequired 同通道 ERROR 停留
                await self._announce_and_halt(task, f"任务执行异常: {exc}")
                return
            # 异常路径必须有语音反馈（issue #206）：否则用户视角是"灵异卡死"
            try:
                await self.ctx.announcer.announce_and_wait("任务执行出错，已复位")
            except Exception as speak_exc:  # noqa: BLE001 - 播报失败不得阻塞复位
                self._log("agent", f"{task.name}_error_speak_failed", str(speak_exc))
            await self._recover_to_idle(task)
            return

        if success:
            self.mark_task_done(task.name)
            await self._finish_task()
        elif task.automatic_recovery_allowed:
            # 无持块的部分完成（工包 F）：已安全落回/未抓取，按原逻辑复位到 IDLE，
            # 不重复播完整成功
            await self._recover_to_idle(task)
        else:
            # 持块/在途中失败返回（工包 F）：ERROR 停留等待显式复位
            await self._halt_to_error(task, "任务中止，机械臂状态待确认")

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
        """停止所有工作，机器人复位（需在 _event_lock 内调用）。

        持块/在途停止（工包 F，issue #1815）：task.requires_reset 为真时不自动
        复位——程序取消不等价机械急停，在途运动异常不派恢复运动，也不在未知
        位置松开吸盘；转 ERROR 停留（闩保持，重复 stop 不清闩），复位语义归
        显式复位指令。
        """
        self._log("agent", "stop", "收到停止指令")
        task = self._active_task
        await self._cancel_current_task()
        # 打断播报（issue #340）：Announcer 清空未播队列（步首预告/失败句全部丢弃）
        # 并掐断在途播报，否则任务取消后队列残留播报会继续发声、与 stopped.wav 叠播
        await self.ctx.announcer.cancel()
        if task is not None and task.requires_reset:
            await self._halt_to_error(task, "任务被停止时机械臂处于持块/在途状态，须显式复位")
            await self._speak_asset("stopped.wav")
            return
        await self._reset_after_agent_event(task)  # 未连接时自动跳过
        self._active_task = None
        await self._speak_asset("stopped.wav")
        self.state = AgentState.IDLE
        self._push_state()

    async def _handle_reset_locked(self, *, announce: bool) -> None:
        """复位收尾：取消当前任务 + 机器人复位 + 一轮状态清空（需在 _event_lock 内调用）。

        语音与文字两条复位入口共用（issue #1019）；announce=True 播报"已复位"
        （仅语音路径，现行为），差异经参数显式表达。ERROR 停留（工包 F）走
        严格复位：reset_checked 回执 commands_completed=True 才清闩回 IDLE。
        """
        self._log("agent", "reset", "收到复位指令")
        task = self._active_task
        halted = task is not None and task.requires_reset
        await self._cancel_current_task()
        # 打断播报（issue #340）：清未播队列 + 掐断在途，"已复位"不得排在预告/失败句之后
        await self.ctx.announcer.cancel()
        if halted or self.state is AgentState.ERROR:
            await self._reset_halted_locked(task, announce=announce)
            return
        self._active_task = None
        await self._reset_after_agent_event(task)  # 未连接时自动跳过
        self._reset_round()
        if announce:
            await self.ctx.announcer.announce_and_wait("已复位，可以重新开始")
        self.state = AgentState.IDLE
        self._push_state()

    async def _reset_halted_locked(self, task: BaseTask | None, *, announce: bool) -> None:
        """ERROR 停留后的显式复位（工包 F，issue #1815）：只消费严格复位回执。

        reset_checked 回执 commands_completed=True 才释放运动枢纽闩、清
        active_task 与一轮状态、回 IDLE；未连接/命令失败/位姿偏离一律保持
        ERROR 与闩（重连不自动继续旧步骤，再次显式复位才重试）。
        """
        recovery = task.recovery_motion if task is not None else None
        if recovery is None:
            recovery = await self.ctx.motion.recovery()
        try:
            receipt = await recovery.reset_halted_task()
        except (TaskCancelledError, asyncio.CancelledError):
            raise  # 复位被取消：保持 ERROR 与闩，交上层
        except Exception as exc:  # noqa: BLE001 - 复位异常不清闩，如实报告
            self._log("agent", "reset_failed", f"复位执行异常: {exc}", level="error")
            if announce:
                await self.ctx.announcer.announce_and_wait("复位未完成，请检查机械臂后重试")
            return
        if not receipt.commands_completed:
            self._log("agent", "reset_incomplete", f"复位未完成（{receipt.reason}），保持停止状态", level="error")
            if announce:
                await self.ctx.announcer.announce_and_wait("复位未完成，请检查机械臂后重试")
            return
        self._active_task = None
        hub = self.ctx.gui.motion_hub if self.ctx.gui is not None else None
        if hub is not None:
            hub.unlatch("agent")
        self._reset_round()
        self.state = AgentState.IDLE
        self._push_state()
        if announce:
            await self.ctx.announcer.announce_and_wait("已复位，可以重新开始")

    async def _halt_to_error(self, task: BaseTask, reason: str) -> None:
        """ERROR 停留（工包 F，issue #1815）：不自动复位，保留恢复信息并闩运动枢纽。

        首次真正接线 AgentState.ERROR：active_task 保留（requires_reset 判据）、
        运动枢纽闩 agent（force 接管不可绕过）；用户显式复位成功才解除。
        """
        self._current_task = None
        self.ctx.cancel.end_task()
        self._active_task = task
        self.state = AgentState.ERROR
        self._push_state()
        self._log("agent", "task_halted", reason, level="error")
        hub = self.ctx.gui.motion_hub if self.ctx.gui is not None else None
        if hub is not None:
            hub.latch("agent", reason=reason)

    async def _announce_and_halt(self, task: BaseTask, reason: str) -> None:
        """ERROR 停留播报 + 停留（工包 F 两分支共用，评审修复 S2）。

        播报失败不得阻塞停留（吞异常留日志）；播报文案只指向「检查后复位」，
        不宣称已复位。
        """
        try:
            await self.ctx.announcer.announce_and_wait("任务执行出错，机械臂状态待确认，请检查后执行复位")
        except Exception as speak_exc:  # noqa: BLE001 - 播报失败不得阻塞 ERROR 停留
            self._log("agent", f"{task.name}_halt_speak_failed", str(speak_exc))
        await self._halt_to_error(task, reason)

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
        # ALL_DONE = 本轮完成标记覆盖注册表全部任务（issue #398）
        if {spec.name for spec in TASK_SPECS} <= self._done:
            await self._speak_asset("all_done.wav")
            self.state = AgentState.ALL_DONE
        else:
            self.state = AgentState.IDLE
        self._push_state()

    # ─── 辅助 ───

    async def _speak_asset(self, filename: str) -> None:
        """播报预合成语音并等待播完。语音离线时立即返回（不阻塞主流程）。"""
        await self.ctx.announcer.announce_file_and_wait(self.ctx.asset(filename))

    async def _reset_after_agent_event(self, task: BaseTask | None) -> None:
        recovery = task.recovery_motion if task is not None else None
        if recovery is None:
            recovery = await self.ctx.motion.recovery()
        await recovery.reset_after_agent_event()

    def _push_state(self) -> None:
        if self.ctx.gui:
            self.ctx.gui.push_state(self.state)

    def _log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self.ctx.log(module, action, data, level)
