# Agent 主控状态机详细设计

> **实现演进说明（2026-07-30）**：任务二单步装配已提取为小而深的
> `AssemblyStepExecutor.execute(step)`；正式 `AssemblyTaskRunner` 与仅供 Web 使用的实验性
> `ColorRecognitionDebugTask` 复用同一业务实现。调试会话纳入 `AgentOrchestrator` 的同一
> 可取消任务生命周期，但不会扩展为通用会话框架。

> **实现演进说明（2026-07-25）**：当前 Agent 实现为 **asyncio 原生 + 服务对象/任务对象** 架构。本文档按
> `src/embodied_agent/agent/` 下当前代码重写，不再保留早期同步架构的细节。

## 概述

Agent 是整个系统的指挥中心，但刻意做薄：只负责状态机、事件分发、停止/复位；
实际的任务流程封装在 `agent/tasks/` 的任务对象里，服务对象（语音/视觉/机器人/AI）通过
`AgentContext` 注入。

**核心原则：严格执行，不跳步，不猜测；任何未预期的错误 → 复位 → 回到 IDLE。**

## Agent 持有的上下文

```python
class AgentOrchestrator:
    def __init__(self, ctx: AgentContext):
        self.ctx = ctx              # 所有服务对象与运行时状态
        self.state = AgentState.IDLE
        self.task1_done = False
        self.task2_done = False
        self._current_task: asyncio.Task | None = None
        self._event_lock = asyncio.Lock()  # 状态校验/迁移短锁
        self._intent_busy = False   # 意图判断防重入（不阻塞停止路径）
```

`AgentContext`（`src/embodied_agent/agent/context.py`）集中持有：

```python
@dataclass
class AgentContext:
    config: AppConfig
    speech: object              # SpeechClient
    vision: VisionService
    robot: RobotService
    ai: AIClient
    world: WorldState           # 已放置/占用状态
    evidence: EvidenceStore     # 证据落盘
    transform: CoordinateTransform
    gui: object = None
    logger: object = None
    cancel: CancellationGuard = field(default_factory=CancellationGuard)  # 协作式中止单一拥有者
```

## 状态机

```
        唤醒（IDLE）/ 唤醒（ALL_DONE）
                    │
                    ▼
              ┌──────────┐
              │  IDLE    │ ◄──────── 复位/停止/异常恢复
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
  ┌──────────┐ ┌──────────┐ ┌──────────┐
  │ TASK1    │ │ TASK2    │ │ STOP/RESET│──► 复位后回 IDLE
  │(场景识别) │ │(智能装配) │ │(快速通道) │
  └────┬─────┘ └────┬─────┘ └──────────┘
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
    EXECUTING_DEBUG = "debug"        # 实验性颜色识别调试的单步执行
    ERROR = "error"                 # 保留状态，当前由 recover_to_idle 直接回 IDLE
    ALL_DONE = "all_done"           # 两个任务都完成
```

## 主循环

```python
async def run(self) -> None:
    """注册语音事件回调后常驻。事件驱动，无轮询逻辑。"""
    self.ctx.speech.on_wakeup(self._on_wakeup)
    self.ctx.speech.on_asr_result(self._on_asr)
    self._push_state()
    while True:
        await asyncio.sleep(3600)
```

## 唤醒与新一轮

```python
async def _on_wakeup(self) -> None:
    async with self._event_lock:
        if self.state == AgentState.ALL_DONE:
            # ALL_DONE 死胡同修复：再次唤醒 = 开新一轮
            self._reset_round()
            self._log("agent", "round_reset",
                      "ALL_DONE 后唤醒：开新一轮（完成标记与放置状态已复位）")
        elif self.state != AgentState.IDLE:
            return
        self.state = AgentState.WAITING
        self._push_state()
        self._log("agent", "wakeup", "唤醒词检测到，等待语音指令")

async def handle_text_command(self, text: str) -> None:
    """文字指令入口（语音备用）。IDLE 状态也接受（先切 WAITING 再走同一流程）。"""
    async with self._event_lock:
        # ... 执行中快速通道见下文 ...
        if self.state == AgentState.ALL_DONE:
            self._reset_round()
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

    # 任务执行中：只响应"停止/复位"（fuzzy 快速匹配，不走大模型）
    if self.state in (AgentState.EXECUTING_TASK1, AgentState.EXECUTING_TASK2):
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

        if intent == "task1":
            await self._speak_asset("start_task1.wav")
            if self.state == AgentState.WAITING:
                self._start_task(SceneRecognitionTask(self.ctx),
                                 AgentState.EXECUTING_TASK1)
        elif intent == "task2":
            await self._speak_asset("start_task2.wav")
            if self.state == AgentState.WAITING:
                self._start_task(AssemblyTaskRunner(self.ctx),
                                 AgentState.EXECUTING_TASK2)
        else:
            await self._speak_asset("not_clear.wav")
            if self.state == AgentState.WAITING:
                self.state = AgentState.IDLE
                self._push_state()
    finally:
        self._intent_busy = False
```

## 意图判断与 fuzzy 优先级设计

```python
# src/embodied_agent/agent/intent.py
FUZZY_RULES: dict[str, list[str]] = {
    # stop 优先："停止装配"必须先命中停止，不能被"装配"截胡
    "stop": ["停止", "停下", "取消", "不做", "暂停", "终止", "别动", "算了"],
    # reset 排在 task1/task2 前："重新开始"含"开始"，会被 task2 截胡
    "reset": ["复位", "重置", "重新开始", "重新来", "再来一轮", "清空"],
    "task1": ["场景", "识别", "任务一", "任务1", "拍照", "看看", "观察", "描述"],
    "task2": ["装配", "组装", "任务二", "任务2", "放置", "抓取", "方块", "开始"],
}

async def judge_intent(text: str, ai_client: AIClient) -> str:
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

## 停止与复位

### 停止入口

```python
async def handle_stop(self) -> None:
    """外部停止入口（GUI 中止按钮 / 语音"停止"）。"""
    async with self._event_lock:
        await self._handle_stop_locked()

async def _handle_stop_locked(self) -> None:
    """停止所有工作，机器人复位（需在 _event_lock 内调用）。"""
    self._log("agent", "stop", "收到停止指令")
    await self._cancel_current_task()
    await self.ctx.robot.reset()        # 未连接时自动跳过
    await self._speak_asset("stopped.wav")
    self.state = AgentState.IDLE
    self._push_state()
```

### 复位入口（全链路）

```python
async def handle_reset(self) -> None:
    """语音复位入口：停止当前工作 + 机器人复位 + 一轮状态复位 + 回报。"""
    async with self._event_lock:
        self._log("agent", "reset", "收到复位指令")
        await self._cancel_current_task()
        await self.ctx.robot.reset()      # 未连接时自动跳过
        self._reset_round()
        await self.ctx.speech.speak("已复位，可以重新开始")
        self.state = AgentState.IDLE
        self._push_state()

def _reset_round(self) -> None:
    """复位一轮状态：完成标记 + 已放置记录。
    机器人动作由各流程自行负责。"""
    self.task1_done = False
    self.task2_done = False
    self.ctx.world.reset()
```

**复位全链路**：语音/文字中的"复位"等关键词 → `fuzzy_match` 命中 `reset`（执行中）或
`judge_intent` 命中 `reset`（WAITING 状态）→ `handle_reset` →
取消当前后台任务 → 机器人复位 → 重置任务完成标记与世界状态 → 语音播报"已复位，可以重新开始" →
回到 `IDLE`。

## 任务生命周期

```python
def _start_task(self, task: BaseTask, executing_state: AgentState) -> None:
    """后台启动任务对象。"""
    self.ctx.cancel.begin_task()
    self.state = executing_state
    self._push_state()
    self._log("agent", f"{task.name}_start", f"开始执行{task.name}")
    self._current_task = asyncio.create_task(self._run_task(task))

async def _run_task(self, task: BaseTask) -> None:
    """任务执行包装：成功标记完成；取消静默；异常复位。"""
    try:
        success = await task.start()
    except (TaskCancelledError, asyncio.CancelledError):
        self._log("agent", f"{task.name}_cancelled", "任务被停止")
        return
    except Exception as exc:
        self._log("agent", f"{task.name}_error", str(exc))
        await self._recover_to_idle()
        return

    if success:
        if task.name == "task1":
            self.task1_done = True
        elif task.name == "task2":
            self.task2_done = True
        if task.name == "color_recognition_debug":
            self._current_task = None
            self.state = AgentState.IDLE
            self._push_state()
        else:
            await self._finish_task()
    else:
        await self._recover_to_idle()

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

颜色识别调试的“下一步”也通过 `_start_task(..., AgentState.EXECUTING_DEBUG)` 创建并跟踪
`asyncio.Task`，不会在路由中启动无主后台协程。因此现有 `POST /api/task/abort` /
`handle_stop` / `_cancel_current_task` 能取消正式任务或调试步骤；停止时
`ColorRecognitionDebugTask` 把内存会话标记为 `cancelled` 并保存已有证据。调试步骤成功后只回
`IDLE` 等待用户显式触发下一步，不设置 `task2_done`，也不进入 `ALL_DONE`。

任务对象必须继承 `BaseTask`：

```python
class BaseTask(ABC):
    name: str = "task"

    def __init__(self, ctx: AgentContext):
        self.ctx = ctx

    @abstractmethod
    async def start(self) -> bool:
        """执行任务。返回是否成功。被停止时抛 TaskCancelledError。"""
```

## 任务一：场景识别

```python
# src/embodied_agent/agent/tasks/scene_task.py
class SceneRecognitionTask(BaseTask):
    name = "task1"

    async def start(self) -> bool:
        ctx = self.ctx
        started = time.monotonic()
        ctx.check_cancel()

        # 1. 移动到任务一场景拍照位，开灯拍照
        await self._goto_obs("scene_obs")
        ctx.check_cancel()
        await ctx.robot.light(True)
        image_path = await ctx.vision.capture_task_card()
        await ctx.robot.light(False)
        ctx.check_cancel()

        if not image_path:
            ctx.log("agent", "task1_capture_fail", "任务卡拍照失败")
            await ctx.speech.speak_file(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_card_image("taskcard1", image_path)

        # 2. 大模型场景识别
        result = await ctx.ai.analyze_scene(image_path)
        ctx.evidence.save_ai_raw("scene", ctx.ai.model_name, result.raw)
        ctx.check_cancel()

        if not result.success:
            ctx.log("agent", "task1_ai_fail", "场景识别失败")
            await ctx.speech.speak_file(ctx.asset("card_failed.wav"))
            return False

        # 3. 播报识别结果
        ctx.log("agent", "scene", result.description)
        await ctx.speech.speak(result.description)
        await ctx.speech.wait_for_tts_done()
        ctx.check_cancel()

        # 4. 完成：证据报告 + 任务完成提示 + 回原点
        ctx.evidence.save_report("task1", {
            "success": True,
            "duration_s": round(time.monotonic() - started, 2),
            "description": result.description,
        })
        await ctx.speech.speak_file(ctx.asset("task_done.wav"))
        await ctx.robot.go_home()
        return True
```

## 任务二：智能装配

```python
# src/embodied_agent/agent/tasks/assembly_task.py
class AssemblyTaskRunner(BaseTask):
    name = "task2"

    async def start(self) -> bool:
        ctx = self.ctx
        started = time.monotonic()
        ctx.check_cancel()
        ctx.world.reset()               # 新一局：清空已放置状态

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

        # 5. 完成：证据报告 + 任务完成提示 + 回原点
        ctx.evidence.save_report("task2", {
            "success": True,
            "duration_s": round(time.monotonic() - started, 2),
            "total": total,
            "done": done,
            "skipped": skipped,
            "tasks": [
                {"seq": t.seq, "block_color": t.block_color,
                 "target_color": t.target_color}
                for t in result.tasks
            ],
        })
        await ctx.speech.speak_file(ctx.asset("task_done.wav"))
        await ctx.robot.go_home()
        return True
```

### 单条装配指令

```python
class AssemblyStepExecutor:
    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def execute(self, step: AssemblyTask) -> AssemblyStepResult:
        """执行一次真实装配，不决定播报、继续或终止策略。"""
        ...
```

**关键设计点**：

- **小而深的共享接口**：`AssemblyStepExecutor.execute(step)` 内部完成托盘占用检查、两个观察位运动、开灯拍照、详细定位、抓取、放置、异色复测和 `WorldState` 更新；调用方只收到包含失败枚举、三态确认和两次详细定位证据的 `AssemblyStepResult`。
- **正式任务拥有正式策略**：`AssemblyTaskRunner` 继续负责任务卡拍照、大模型解析、复述、可选三点建图、进度播报，以及可预期失败后“跳过并继续”的策略。
- **调试任务拥有调试策略**：`ColorRecognitionDebugTask` 只执行当前会话的一步；任何可预期失败或未预期异常都立即把会话标记为失败并保留结果，不跳过到后续步骤。
- **复述播报**：解析出装配指令后先语音复诵一遍，让用户确认。
- **跳过已占用托盘**：通过 `WorldState.is_occupied` 避免重复放置。
- **缺失方块跳过**：源区找不到对应颜色方块时语音说明并继续下一条。
- **三态放置确认**：异色通过 `vision.confirm_placed` 得到已确认/异常；同色在当前颜色检测信号下记为“不可判定”，机械臂放置命令正常完成后按完成处理且不播报异常。

### 实验性颜色识别调试会话

`ColorRecognitionDebugSession` 是颜色识别 Web 调试的内存态对象，不属于正式任务模型，也不作为
通用会话基础设施：

- 新建时必须显式确认物块与托盘已恢复初始现场；步骤数限制为 1～6，方块颜色与目标托盘颜色分别不可重复。
- 严格预检机器人和视觉真实探活、OpenCV 后端、`source_area_obs` /
  `target_area_obs` 点位、两个观察位的默认 Homography，以及本次步骤涉及的逐色档案；失败时不运动。
- 会话状态为 `inactive`、`ready`、`running`、`completed`、`failed`、`cancelled`；同一时间只允许一个活动会话。
- 用户每次显式触发“下一步”。步骤间保留同一个 `WorldState`，使后续托盘识别能够排除前一步已经放置的同色方块。
- 每步完成、失败或取消都会把当前会话快照写入 `data/evidence/`；进程重启后会话不恢复。
- `reset()` 是 ready 态（步间等待）的显式轻量出口（issue #131）：仅 ready 态可用，内部先
  `cancel()`——当前步标记 cancelled、存证据；随后清空 `_steps`/`_current_index`/`_precheck`/
  `_error`，状态回 `inactive`，这等同于删除会话，前端旧会话面板随之消失，可直接重新 create。
  非 ready 态抛 `DebugSessionError("session_not_ready")`（running 态须先走任务中止路径，
  任务取消会调 `cancel()` 使会话转 cancelled）。注意：既有中止路径
  （`GuiServer.handle_stop()` → `AgentOrchestrator._handle_stop_locked()`）在 READY 态本就会
  调 `session.cancel()`，但它同时停止任务并重置机器人，且保留旧会话快照；`reset()` 提供的是
  不影响任务与机器人的轻量专用出口。

## 任务完成与 ALL_DONE

```python
async def _finish_task(self) -> None:
    """单任务完成后的判断。"""
    self._current_task = None
    if self.task1_done and self.task2_done:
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
async def _recover_to_idle(self) -> None:
    """异常/失败后恢复到 IDLE。"""
    self._current_task = None
    self.ctx.cancel.end_task()
    await self.ctx.robot.reset()
    self.state = AgentState.IDLE
    self._push_state()
```

任何未预期的任务异常都会触发机器人复位并回到 `IDLE`。

## 配置热更新

```python
# src/embodied_agent/agent/context.py
async def apply_config(self, changed_keys: set[str]) -> list[str]:
    """把 config 最新值热更新到各服务对象（Web 保存配置后调用）。"""
    cfg = self.config
    restart: list[str] = []

    # AI 大模型：标量直换，连接参数变化重建底层 client
    self.ai.apply_config(...)
    # 语音服务地址：断开靠自动重连接新地址
    await self.speech.apply_config(cfg.speech_url)
    # 视觉：host/port 变化自动重连
    await self.vision.apply_config(...)
    # 机器人：断开即惰性重连（机器人恒为服务端，PC 主动连接）
    await self.robot.apply_config(...)
    # 固定偏移：仅当用户显式改了 compensation_* 才经机器人服务同步
    if changed_keys & {"compensation_dx", "compensation_dy",
                       "compensation_dz", "compensation_dr"}:
        self.robot.set_transform_offset(...)
    # 结构性参数：Web 服务端口 / 检测后端需重启
    restart.extend(k for k in ("web_port", "log_ingest_port", "vision_backend")
                   if k in changed_keys)
    return restart
```

- **标量参数**（AI 温度、token、速度/偏移等）立即生效。
- **连接参数**（host/port/url）变化时自动重连。
- **结构性参数**（`web_port`、`log_ingest_port`、`vision_backend`）无法热更新，
  函数返回对应字段名，提示用户重启。

## 证据落盘

```python
# src/embodied_agent/agent/evidence.py
class EvidenceStore:
    def __init__(self, root: str = "./data/evidence"):
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def save_card_image(self, tag: str, image_path: str) -> str
    def save_ai_raw(self, tag: str, model: str, raw: str) -> str
    def save_assembly(self, tasks: list, model: str, raw: str) -> str
    def save_report(self, tag: str, report: dict) -> str
```

保存内容（`data/evidence/`）：

- 任务卡原图：`taskcard{1,2}_{ts}.jpeg`
- 大模型原始响应：`ai_raw_{tag}_{ts}.txt`（含模型名/时间戳）
- 装配指令 JSON：`assembly_{ts}.json`
- 任务报告：`report_{tag}_{ts}.json`

每次写入立即落盘，满足任务书"大模型解析过程需要以文本形式保存，要有时间戳"的要求。

## 文件结构

```
src/embodied_agent/agent/
├── __init__.py
├── orchestrator.py       # AgentOrchestrator 主类
├── state.py              # AgentState 枚举
├── intent.py             # judge_intent + fuzzy_match
├── context.py            # AgentContext + apply_config
├── evidence.py           # EvidenceStore 证据落盘
└── tasks/
    ├── __init__.py
    ├── base.py           # BaseTask 抽象基类
    ├── scene_task.py     # SceneRecognitionTask
    ├── assembly_step.py  # AssemblyStepExecutor：正式/调试共享单步业务
    ├── assembly_task.py  # AssemblyTaskRunner：正式任务二策略
    └── color_recognition_debug.py
                           # 实验性内存会话与 ColorRecognitionDebugTask
```
