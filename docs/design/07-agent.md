# Agent 主控状态机详细设计

## 概述

Agent 是整个系统的指挥中心，但刻意做薄：只负责状态机、事件分发、停止/复位；
实际的任务流程封装在 `agent/tasks/` 的任务对象里，服务对象（语音/视觉/机器人/AI）通过
`AgentContext` 注入。

**核心原则：严格执行，不跳步，不猜测；任何未预期的错误 → 复位 → 回到 IDLE；持块/在途/
去向不明等物理状态异常 → ERROR 停留，须显式复位（工包 F #1815）。**

## Agent 持有的上下文

```python
class AgentOrchestrator:
    def __init__(self, ctx: AgentContext):
        self.ctx = ctx              # 所有服务对象与运行时状态
        self.state = AgentState.IDLE
        self._done: set[str] = set()  # 本轮已完成任务的注册表 name（issue #398）
        self._current_task: asyncio.Task | None = None
        self._active_task: BaseTask | None = None
        self._event_lock = asyncio.Lock()  # 状态校验/迁移短锁
        self._intent_busy = False   # 意图判断防重入（不阻塞停止路径）
```

`AgentContext`（`src/embodied_agent/agent/context.py`）集中持有：

```python
@dataclass
class AgentContext:
    config: AppConfig
    speech: SpeechProtocol        # 输入侧：唤醒/ASR 回调、连接管理
    announcer: AnnouncerProtocol  # Agent 层播报唯一入口（issue #340）
    vision: VisionService
    robot: RobotService
    motion: MotionManager         # 运动配置快照；任务经 start_task1/start_task2 取 motion flow
    ai: AIProtocol
    workspace: AssemblyWorkspace  # 任务二台面模型 aggregate（已放置/占用/建图先验/板位姿裁决）
    evidence: EvidenceStore       # 证据落盘
    stations: ObservationStationStore  # 任务二观测站位配置（issue #550）
    gui: GuiProtocol | None = None
    logger: LoggerProtocol | None = None
    cancel: CancellationGuard = field(default_factory=CancellationGuard)  # 协作式中止单一拥有者
```

取消与状态字段细节：

- `CancellationGuard` 是协作式中止的单一拥有者：任务对象在构造期注入同一实例，
  在服务调用之间调 `guard.checkpoint()`；抢占侧由 orchestrator `_cancel_current_task()`
  发 `request_cancel()` + `asyncio.Task.cancel()`，`_run_task` 统一 catch
  `TaskCancelledError | asyncio.CancelledError`。`begin_task/end_task` 生命周期只由
  orchestrator 调用，任务对象不得自调。
- 任务二深模块（单步执行/板跟随/视觉搜索/建档/恢复）不再接收 `AgentContext`，改为
  构造期显式窄依赖（issue #429）；任务对象构造签名：
  `SceneRecognitionTask(ctx, cancel)`、
  `AssemblyTaskRunner(ctx, cancel, *, board_follow=None, visual_search=None, measurement=None, recovery=None)`，
  生产由 `registry.py` 的 `task2_factory` 恒接线。

## 状态机

```
        唤醒（IDLE）/ 唤醒（ALL_DONE）
                    │
                    ▼
              ┌──────────┐
              │  IDLE    │ ◄──── 停止/复位/异常恢复
              └────┬─────┘
                   │ on_wakeup
                   ▼
              ┌──────────┐
              │ WAITING  │ ◄──────── 等待语音/文字指令
              └────┬─────┘
                   │ ASR / 文字命令
        ┌──────────┼──────────┐
        │          │          │
        ▼          ▼          ▼
  ┌──────────┐ ┌──────────┐ ┌──────────────┐
  │ TASK1    │ │ TASK2    │ │ STOP / RESET │──► 复位后回 IDLE
  │(场景识别) │ │(智能装配) │ │  (快速通道)  │
  └────┬─────┘ └────┬─────┘ └──────────────┘
       │            │
       │            │ 持块/在途/去向不明（HaltRequired / requires_reset）
       │            ▼
       │     ┌──────────┐
       │     │  ERROR   │──── 显式复位通过（reset_checked）──► IDLE
       │     └──────────┘
       │            │
       └──────┬─────┘
              │ 两个都完成
              ▼
         ┌──────────┐
         │ ALL_DONE │ ◄──── 再次唤醒 = _reset_round 开新一轮
         └──────────┘
```

## 状态定义

```python
class AgentState(Enum):
    IDLE = "idle"                   # 等待唤醒
    WAITING = "waiting"             # 已唤醒，等待语音指令
    EXECUTING_TASK1 = "task1"       # 执行场景识别
    EXECUTING_TASK2 = "task2"       # 执行智能装配
    ERROR = "error"                 # 持块/在途/去向不明异常后停留（工包 F #1815）：须显式复位才回 IDLE
    ALL_DONE = "all_done"           # 本轮注册表任务全部完成
```

## 主循环

```python
async def run(self) -> None:
    """注册语音事件回调后常驻。事件驱动，无轮询逻辑。"""
    self.ctx.speech.on_wakeup(self._on_wakeup)
    self.ctx.speech.on_asr_result(self._on_asr)
    self.ctx.speech.on_asr_failed(self._on_asr_failed)  # ASR 引擎不可用事件（issue #1058）
    self._push_state()
    while True:
        await asyncio.sleep(3600)
```

## 唤醒与新一轮

```python
async def _on_wakeup(self) -> None:
    async with self._event_lock:
        if self._external_operation_busy():
            self._log("agent", "wakeup_ignored", "放置校正会话占用机械臂，忽略唤醒")
            return
        if self.state == AgentState.ALL_DONE:
            # ALL_DONE 死胡同修复：再次唤醒 = 开新一轮
            self._reset_round()
            self._log("agent", "round_reset",
                      "ALL_DONE 后唤醒：开新一轮（完成标记与放置状态已复位）")
        elif self.state != AgentState.IDLE:
            if self.state in _EXECUTING_STATES:
                # 任务执行中唤醒（issue #340）：服务端 cancel_on_wakeup 掐在途播报的
                # agent 侧镜像——清未播队列，防止排队的预告句在唤醒后继续发声
                await self.ctx.announcer.cancel()
            return
        self.state = AgentState.WAITING
        self._push_state()
        self._log("agent", "wakeup", "唤醒词检测到，等待语音指令")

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
                await self._handle_reset_locked(announce=False)  # 文字复位不播报
            else:
                self._log("agent", "text_ignored", "任务执行中，忽略非停止/复位文字指令")
            return
        if self.state is AgentState.ERROR:
            # ERROR 停留（工包 F）：文字通道是手动复位入口；非复位指令一律拒绝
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
            self._log("agent", "text_ignored",
                      f"当前状态 {self.state.value}，忽略文字指令")
            return
    await self._on_asr(text)
```

## ASR 结果 → 意图判断

```python
async def _on_asr(self, text: str) -> None:
    self._log("agent", "asr_received", f"识别文本: {text}")

    if self._external_operation_busy():
        fuzzy = fuzzy_match(text)
        if fuzzy == "stop" and self._external_operation_cancel is not None:
            await self._external_operation_cancel()
        else:
            self._log("agent", "asr_ignored", "放置校正会话占用机械臂，忽略普通任务指令")
        return

    # ERROR 停留（工包 F）：语音通道与文字/GUI 同开复位；stop 受理但保持停留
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
        self._log("agent", "asr_ignored",
                  f"当前状态 {self.state.value}，忽略识别结果（需先喊唤醒词）")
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
            self._log("agent", "intent_aborted",
                      f"状态已变为 {self.state.value}，放弃启动任务")
            return

        # 任务启动经注册表分发（issue #398）：intent name → TaskSpec
        # （start_asset / executing_state / factory），不再各自特判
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
```

`_on_asr_failed`（issue #1058）：ASR 引擎初始化失败/识别器未加载时，服务端不再发
`asr.final` 空串而是发失败事件——与正常空识别区分，不触发空意图 LLM 调用与「没听清」
播报，只留 error 级日志并复位回 IDLE，提示改用文字指令通道。

## 意图判断与 fuzzy 优先级设计

```python
# src/embodied_agent/agent/intent.py
_STOP_KEYWORDS = ("停止", "停下", "取消", "不做", "暂停", "终止", "别动", "算了")
_RESET_KEYWORDS = ("复位", "重置", "重新开始", "重新来", "再来一轮", "清空")

FUZZY_RULES: dict[str, tuple[str, ...]] = {
    # stop 优先匹配："停止装配"必须先命中停止，不能被"装配"截胡
    "stop": _STOP_KEYWORDS,
    # reset 必须排在任务关键词前："重新开始"含"开始"，会被任务关键词截胡
    "reset": _RESET_KEYWORDS,
    # 任务关键词来自注册表（registry.TASK_SPECS），顺序即注册表顺序
    **{spec.name: spec.fuzzy_keywords for spec in TASK_SPECS},
}

async def judge_intent(text: str, ai_client: AIProtocol) -> str:
    """意图判断：大模型 → 模糊匹配兜底 → unknown。"""
    try:
        result = await ai_client.recognize_intent(text)
        if result.intent != "unknown":
            return result.intent
    except Exception:
        pass
    return fuzzy_match(text)
```

**优先级设计理由**：

1. `stop` 放在第一位，因为像"停止装配"这样的句子同时包含 `stop` 关键词"停止"和 `task2` 关键词"装配"；
   人想中止当前动作，必须优先命中停止。
2. `reset` 放在 `task1`/`task2` 之前，因为"重新开始"包含 `task2` 关键词"开始"；
   若 `task2` 先匹配，用户想复位的意图会被误判成启动装配。
3. 兜底逻辑仍用大模型先判断，只有在 LLM 失败或返回 `unknown` 时才使用 fuzzy 匹配。
4. 任务关键词（task1/task2）集中在 `registry.py` 的 `TASK_SPECS`，加任务只在注册表加一行，
   顺序即 fuzzy 匹配顺序；stop/reset 两个非任务意图固定排在任务关键词之前。

## 停止与复位

### 停止入口

```python
async def handle_stop(self) -> None:
    """外部停止入口（GUI 中止按钮 / 语音"停止"）。"""
    if self._external_operation_busy() and self._external_operation_cancel is not None:
        await self._external_operation_cancel()
        return
    async with self._event_lock:
        await self._handle_stop_locked()

async def _handle_stop_locked(self) -> None:
    """停止所有工作（需在 _event_lock 内调用）。

    持块/在途停止（工包 F #1815）：task.requires_reset 为真时不自动复位——
    程序取消不等价机械急停，在途运动异常不派恢复运动，也不在未知位置松开
    吸盘；转 ERROR 停留（运动枢纽闩保持），复位语义归显式复位指令。
    """
    self._log("agent", "stop", "收到停止指令")
    task = self._active_task
    await self._cancel_current_task()
    # 打断播报（issue #340）：清空未播队列 + 掐断在途，否则任务取消后残留播报
    # 会继续发声、与 stopped.wav 叠播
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
```

### 复位入口（全链路）

```python
async def handle_reset(self) -> None:
    """语音复位入口：停止当前工作 + 机器人复位 + 一轮状态复位 + 回报。"""
    if self._external_operation_busy() and self._external_operation_cancel is not None:
        await self._external_operation_cancel()
        return
    async with self._event_lock:
        await self._handle_reset_locked(announce=True)

async def _handle_reset_locked(self, *, announce: bool) -> None:
    """复位收尾（需在 _event_lock 内调用）。语音与文字两条复位入口共用
    （issue #1019）；announce=True 播报"已复位"（仅语音路径）。ERROR 停留
    （工包 F）走严格复位：reset_checked 回执 commands_completed=True 才清闩回 IDLE。"""
    self._log("agent", "reset", "收到复位指令")
    task = self._active_task
    halted = task is not None and task.requires_reset
    await self._cancel_current_task()
    # 打断播报（issue #340）：清未播队列 + 掐在途，"已复位"不得排在预告/失败句之后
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

def _reset_round(self) -> None:
    """复位一轮状态：完成标记 + 任务二工作区已放置记录。
    机器人动作由各流程自行负责。"""
    self._done.clear()
    self.ctx.workspace.reset_game()
```

**复位全链路**：语音/文字中的"复位"等关键词 → `fuzzy_match` 命中 `reset`（执行中 / ERROR 态）或
`judge_intent` 命中 `reset`（WAITING 状态）→ `handle_reset`（语音，播报）/
`_handle_reset_locked(announce=False)`（文字复位分支，不播报）→
取消当前后台任务 → `announcer.cancel()` 清未播队列并掐在途 → 常规路径（无持块）：
机器人复位 → 重置任务完成标记与任务二工作区 →（语音路径）播报"已复位，可以重新开始" → 回到 `IDLE`。
ERROR 停留路径（持块/在途/去向不明）：`_reset_halted_locked` 调 `recovery.reset_halted_task()`，
只消费 `reset_checked` 回执 `commands_completed=True` 才释放运动枢纽闩、清一轮状态回 `IDLE`；
未连接/命令失败/重连未再复位一律保持 ERROR 与闩（工包 F #1815）。

## 任务生命周期

```python
def _start_task(self, task: BaseTask, executing_state: AgentState) -> None:
    """后台启动任务对象（需先激活运动枢纽）。"""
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

async def _run_task(self, task: BaseTask) -> None:
    """任务执行包装：成功标记完成；取消静默；异常复位；halt 进 ERROR 停留。"""
    try:
        success = await task.start()
    except (TaskCancelledError, asyncio.CancelledError):
        self._log("agent", f"{task.name}_cancelled", "任务被停止")
        return  # handle_stop 负责复位与状态
    except HaltRequired as exc:
        # ERROR 停留（工包 F #1815）：物理状态不允许无持块自动收尾——不自动复位、
        # 不播"已复位"、不标记任务完成；捕获顺序在通用 Exception 之前
        self._log("agent", f"{task.name}_halted", f"第{exc.step}步 phase={exc.phase}: {exc}", level="error")
        await self._announce_and_halt(task, str(exc))
        return
    except Exception as exc:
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
        # 无持块的部分完成（工包 F）：已安全落回/未抓取，按原逻辑复位到 IDLE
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
```

任务对象必须继承 `BaseTask`：

```python
class HaltRequired(RuntimeError):
    """任务须以 ERROR 停留收尾（工包 F #1815）：恢复协调判定当前物理状态不允许
    无持块自动收尾（吸盘可能仍持有物块/运动在途去向不明）。orchestrator 只
    import BaseTask 即可捕获，不被迫 import 具体 step/恢复实现。"""

class BaseTask(ABC):
    name: str = "task"

    def __init__(self, ctx: AgentContext):
        self.ctx = ctx

    @property
    def automatic_recovery_allowed(self) -> bool:
        """是否允许无持块自动收尾（缺省 True；任务二按最近执行步派生）。"""
        return True

    @property
    def requires_reset(self) -> bool:
        """是否处于须显式复位才可继续的状态（缺省 False；工包 F）。"""
        return False

    @abstractmethod
    async def start(self) -> bool:
        """执行任务。返回是否成功。被停止时抛 TaskCancelledError。"""
```

## 任务一：场景识别

```python
# src/embodied_agent/agent/tasks/scene_task.py
class SceneRecognitionTask(BaseTask):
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

        # 4. 完成：证据报告 + 任务完成提示 + 回原点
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
```

流程：移动到任务一场景拍照位 → 拍照（灯光不自动开关，程序不开灯也不关灯，灯光仅前端手动
控制，issue #794）→ 大模型场景识别 → 证据落盘 → 播报识别结果 → 播报完成 + 回原点。
取消检查点全部走构造期注入的 `CancellationGuard.checkpoint()`。

## 任务二：智能装配

`AssemblyTaskRunner`（`src/embodied_agent/agent/tasks/assembly/task.py`）是整卡编排者：
拍任务卡2 → 大模型解析装配指令 → 开场总起句（与建档并行）→ 逐条抓放（步首预告）→
整卡报告。全部对外可见状态经 `_emit_activity` 发 `TaskActivity` 事件（issue #393）：
播报文案由事件渲染（逐字锁定），GUI 投影消费同一事件，取代旧「播报文案 → wire 日志
回流 → 正则解析」回路。单条驱动入口 `execute_one(task, total, *, motion)` 公开
（issue #803，测试/运维直调；生产路径仅 `start()` 内部调用），返回 `StepOutcome`。

### 装配契约

`AssemblyTask`（`src/embodied_agent/ai/models.py`）为扁平四字段
（`seq` / `block_color` / `target_kind` / `target_color`，issue #1809），原始序号另存
`raw_seq`：

- `target_kind = "tray"`：放入托盘槽（`target_color` 为槽色，仅六色，`tray` 入槽）；
- `target_kind = "block"`：叠放到已入槽承载方块（`target_color` 为承载方块色，仅六色，
  最多两层叠放）。

单步缺字段、颜色未知/不支持、`target_kind` 非法或序号无法处理时进入
`UnresolvedAssemblyStep`（保留原始字段与原因，占步骤位不执行），不因单步错误否定整张
任务卡；也不做兼容转换（旧 3 键输出缺 `target_kind` → 整体不可执行）。

### 执行模型

单条装配由 `AssemblyStepState` 驱动 `AssemblySequence` 执行显式动作序列（工包 E，
issue #1814），取代旧 `AssemblyStepExecutor.execute(step)` 单步形态。动作间数据全部
显式挂 `AssemblyStepState` 传递（geometry / 双 selection / origin / carried_orientation /
phase / recheck_measurement / recovery 留痕），不靠隐式实例变量取数。

- **tray 序列（入槽）**：资源预检（源块本局唯一 + 目标槽未占用）→ 槽定位/原板跟随 →
  源定位/归中 → 记 origin → pick → 原入槽 place → S+H 复检 → 提交槽关系（`confirm_support`）；
- **stack 序列（叠放）**：资源预检（源块唯一 + 承载已验证入槽 + 承载顶未被占用）→
  抓取前承载现拍确认 → 源定位/归中 → pick → 持块返回目标区再测承载（现拍确认未被移动）→
  定向 place（`place_on_block`）→ 回目标区观察位 → S+2H 复检 → 提交叠放关系（`record_stack`）。

等高任务几何可用（OpenCV 后端 + 平面存档 + 归中测量接线，`vision.surface_tasks_available()`）
时走上述显式序列；不可用时 tray 目标走 `_execute_tray_legacy`（VM 六色 N+0 兼容路径，
行为与既往一致），block 目标显式 failed（`surface_backend_unavailable`，不发起运动
不冒充成功）。序列异常（通信/运动/几何失效）包装 `AssemblySequenceError`（state/phase
留痕）上抛，恢复编排归 `AssemblyRecovery`。抓放目标高度组装经
`VisionService.build_pick_target` / `build_place_target` / `build_stack_target` 单点
（issue #637，全触摸链 z 语义下沉视觉服务）。

### 位置先验建档

`AssemblyPositionPriorBuilder.build(motion=motion)`（`tasks/assembly/prior.py`）在
`ctx.config.capture_positions == 3` 时调用，与总起句播报并行。建档 = 目标区主观察位
**一帧六槽同帧全检**（issue #341，ADR 0014）：恒建全六槽、与任务卡内容无关
（#1944——板跟随重建整板刚体位姿至少需要 2 个锚点，单槽小卡曾单锚不可重建整卡 0/2），
各槽位置 + 当帧框角直接写入 `AssemblyWorkspace`（`record_mapping`）；块侧不建图
（块乱动是常态，每次抓取现拍现找）。默认站位常量 `DEFAULT_TRAY_MAPPING_STATION`。
同色多候选唯一性守卫（issue #1864）：取距既有先验最近者；无先验又有多候选时经名义
网格刚体推断（#1948）就近选择，仍不可行则跳过该槽建档（诚实不猜）。只有已有本地颜色
档案的颜色可写入建档（OpenCV），VM 保留逐色检测；建档缺失不阻断正式装配。

### 观察站位

站位清单配置化为 `runtime_config/observation_stations.json`（issue #550）：
2 个固定主观察位（source/target 两区）各挂 0~N 个子观察点（子点位 = waypoints.json
点位名）；子点位只示教坐标，标定属主/检测类别从所属区主观察位派生。`ObservationStationStore`
是文件 backed 仓库，`StationProvider` Protocol 是 visual_search 与测试 fake 的共同接缝。
建档只取目标区主观察位（`DEFAULT_TRAY_MAPPING_STATION`）；反应式视觉搜索
（`VisualSearcher`，issue #341）按配置遍历主观察位 + 子观察点。观察位选择/goto/跳过
收敛为 `sequence.py` 模块级公共函数（`resolve_obs_station` / `obs_move_for` /
`goto_observation`），恢复协调复用同一事实源。

### 异常恢复

`AssemblyRecovery`（`tasks/assembly/recovery.py`，工包 F #1815）是任务二持块异常原位
归还与恢复失败停留的唯一协调者：窄依赖 robot/vision/log/cancel（+归中复检同形入口 +
站位子观察点遍历），原位/携带判定归 vision 的 `inspect_source_origin` /
`inspect_carried_block`，归还运动归 `Task2Motion.return_to_source`。确定流程：

1. **硬故障**（`RobotCommandError`/`ConnectionError`/`GeometryChangedError`，沿 cause 链
   识别）或抓/放在途（pick/place_in_progress）一律 halted 不移动放回——在途位置未知，
   不存在可证明安全的自动放回；
2. 可恢复感知故障才进入原位检查：从本步观察站位起（preferred/缺省主位），blocked/unknown
   可试本区子观察点复核；
3. `original_present` → not_picked（不释放、不再抓）；原位 empty + 携带双帧基线证据才归还
   （目标 = 源顶 T+H **不减抓取 press**、原始源角、origin 原始 xy），SOURCE_BLOCK 表面复检
   通过才 returned——**归还不代表原装配指令完成**（占用状态由上层保留）；
4. release 后复检失败深查（仅无落点证据 `not_detected` 触发）：区分仍持有（转归还）/
   已脱离且落点有证据（`released_at_target`，保守占用继续独立步骤）/ 无法确认（failed
   记失败继续整卡）；
5. halted 只剩硬故障与抓放在途物理安全域；failed = 恢复穷尽/证据不足记失败继续整卡
   （ADR 0030：业务路径不停机）。用户 stop 经 checkpoint 原样上抛不再派运动。

### 分句播报

总起句 + 步首分句合计满足任务书”复述指令内容”要求。播报文案由
`TaskActivity.announcement_text()` 逐字锁定（回放 e2e 的 spoken 断言为行为锁）；叠放步
（`target_kind == "block"`）分句为「第 N 步，把 X 方块叠放到 Y 方块上」形态，入槽步为
「第 N 步，把 X 方块放到 Y 托盘上」。播报 fire-and-forget（入队即返），运动不等播报；
Announcer FIFO 保证失败句先于下一步预告句播完，不串台不盖播。

### 整卡报告与失败策略

每步产出 `StepOutcome`（completed/skipped/failed/blocked/unresolved 五态），整卡由唯一
纯函数 `summarize_steps` 汇总（`TaskRunReport`：COMPLETED / COMPLETED_WITH_SKIPS /
FAILED 三态，`report.py`）；`start() -> bool` 仅全成功返回 True，部分/零成功播报差异
文案。资源态失败（重复源/承载未验证/占用/不可见）归 blocked 静默留痕，严重失败（复检
失败/叠放接线不可用）归 failed；失败播报按 2026-09-28 决赛裁决走中性收尾（不暴露失败
措辞，细节走 GUI 状态码与日志）。

### 灯光

任务二不自动开关灯光（同任务一：灯光仅前端手动控制，程序不自动开关，issue #794）。

## 任务完成与 ALL_DONE

```python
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
```

**ALL_DONE 死胡同修复**：早期实现进入 `ALL_DONE` 后无法再次启动；当前实现中，
`_on_wakeup` 与 `handle_text_command` 在 `ALL_DONE` 状态下都会调用 `_reset_round()`，
清空完成标记与已放置状态，从而开启新一轮任务。

## 异常恢复

```python
async def _recover_to_idle(self, task: BaseTask) -> None:
    """异常/失败后恢复到 IDLE。"""
    self._current_task = None
    self.ctx.cancel.end_task()
    await self._reset_after_agent_event(task)
    self._active_task = None
    self.state = AgentState.IDLE
    self._push_state()
```

任何未预期的任务异常都会触发机器人复位并回到 `IDLE`——除非任务处于持块/在途/去向不明
物理状态（`automatic_recovery_allowed=False`），此时与 `HaltRequired` 同通道进
`AgentState.ERROR` 停留：不自动复位、不播「已复位」、不标记完成，运动枢纽闩 agent，
仅显式复位（`reset_checked` 回执 `commands_completed=True`）清闩回 IDLE（工包 F #1815）。

# ─── 辅助 ───

```python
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
```

## 配置热更新

Agent 侧配置热更新已收口到 `ConfigCommitter`（验证 → diff → 按字段分类热应用 → 原子写 `.env`），`AgentContext.apply_config` 已删除。字段分类、`restart_required` 判定与各服务对象的 `apply_config` 语义见 `01-config.md`「Web 保存流程」与「各模块热更新语义」。

手动六自由度放置校正已整套退役（issue #594），放置链不再有人工样本层；抓放终点使用标定工作高度本身，不存在旧 `pick_press_offset` 配置。

## 证据落盘

```python
# src/embodied_agent/agent/evidence.py
class EvidenceStore:
    def __init__(self, root: str = "./data/evidence"):
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    async def save_card_image(self, tag: str, image_path: str) -> str
    async def save_ai_raw(self, tag: str, model: str, raw: str) -> str
    async def save_assembly(self, result, model: str) -> str
    async def save_report(self, tag: str, report: dict) -> str
```

保存内容（`data/evidence/`）：

- 任务卡原图：`taskcard{1,2}_{ts}.jpeg`
- 大模型原始响应：`ai_raw_{tag}_{ts}.txt`（含模型名/时间戳）
- 装配指令 JSON：`assembly_{ts}.json`（含 `card_total`/`executable_total`/`unresolved_total`/
  `tasks`/`unresolved_steps`/`issues`，成功、失败与整卡拒绝一律落盘，issue #1809）
- 任务报告：`report_{tag}_{ts}.json`

所有方法均 `async`，I/O 经 `asyncio.to_thread` 封装（禁止事件循环内阻塞 I/O），错误原样
报告。每次写入立即落盘，满足任务书"大模型解析过程需要以文本形式保存，要有时间戳"的要求。

## 文件结构

```
src/embodied_agent/agent/
├── __init__.py
├── orchestrator.py       # AgentOrchestrator 主类（状态机/事件分发/停止复位/ERROR 停留）
├── state.py              # AgentState 枚举
├── registry.py           # 任务注册表：TaskSpec + TASK_SPECS（issue #398）
├── intent.py             # judge_intent + fuzzy_match（任务关键词由注册表派生）
├── context.py            # AgentContext + CancellationGuard + TaskCancelledError
├── protocols.py          # Speech/Announcer/Gui/Logger Protocol（structural typing）
├── evidence.py           # EvidenceStore 证据落盘（全部 async）
├── workspace.py          # AssemblyWorkspace：任务二台面模型 aggregate
└── tasks/
    ├── __init__.py
    ├── base.py           # BaseTask 抽象基类 + HaltRequired（工包 F）
    ├── task_activity.py  # TaskActivity/TaskActivityKind：结构化事件 + 播报文案渲染（issue #393）
    ├── scene_task.py     # SceneRecognitionTask（任务一）
    ├── assembly/         # 任务二装配域子包（七件内聚）
    │   ├── task.py       # AssemblyTaskRunner：整卡编排（解析/总起句/逐条抓放/报告）
    │   ├── step.py       # AssemblyStepExecutor：单步调度入口（AssemblyStepState → AssemblySequence）
    │   ├── models.py     # AssemblyStepState/AssemblyPhase/结果三类型/恢复域类型（工包 E/F）
    │   ├── sequence.py   # tray/stack 显式动作序列与薄驱动 + 观察位公共函数
    │   ├── recovery.py   # AssemblyRecovery：持块异常原位归还（工包 F #1815）
    │   ├── prior.py      # AssemblyPositionPriorBuilder + MappingStation + DEFAULT_TRAY_MAPPING_STATION
    │   └── report.py     # StepOutcome / summarize_steps / TaskRunReport（issue #1809）
    ├── observation_stations.py  # ObservationStationStore：站位配置化（issue #550）
    ├── board_follow.py   # BoardPoseFollower：板位姿跟随薄协调层（单口 resolve）
    └── visual_search.py  # VisualSearcher：反应式视觉搜索（issue #341）
```
