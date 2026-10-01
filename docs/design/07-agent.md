# Agent 主控状态机详细设计

> **实现演进说明（2026-07-30）**：任务二单步装配已提取为小而深的
> `AssemblyStepExecutor.execute(step)`；正式 `AssemblyTaskRunner` 通过该执行器执行单步业务。

> **实现演进说明（2026-08-05，issue #240）**：实验性"任务二识别调试"已整体删除：
> `ColorRecognitionDebugSession/Task`、`EXECUTING_DEBUG` 状态与编排器内相关分支全部移除，
> 正式任务一/任务二生命周期不受影响。

> **实现演进说明（2026-08-12，issue #340/#343）**：任务一/任务二的所有业务播报已迁移到
> `ctx.announcer`（`src/embodied_agent/speech/announcer.Announcer`）。任务二不再使用
> `create_task` 后台长复述，改为"总起句 + 步首分句"；播报与运动解耦，无"进循环前收口"。
> 详见 ADR 0015。

> **实现演进说明（2026-07-25）**：当前 Agent 实现为 **asyncio 原生 + 服务对象/任务对象** 架构。本文档按
> `src/embodied_agent/agent/` 下当前代码重写，不再保留早期同步架构的细节。

> **实现演进说明（2026-08-15，issue #429）**：`AgentContext` 已瘦身——不再承载
> `board_follow`/`visual_search` 构造后注入字段与 `check_cancel()` 代理；任务对象构造期收窄依赖
> （`SceneRecognitionTask(ctx, cancel)`、`AssemblyTaskRunner(ctx, cancel, *, board_follow=None, visual_search=None)`），
> 深模块（单步执行/板跟随/视觉搜索/建档）构造签名见 `src/embodied_agent/agent/AGENTS.md`。
> 下文示例中的 `AgentContext` 字段与任务构造调用为演进前形态，仅示意。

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
    speech: object              # SpeechClient（输入侧：唤醒/ASR 回调、连接管理）
    announcer: AnnouncerProtocol  # Agent 层播报唯一入口（issue #340）
    vision: VisionService
    robot: RobotService
    ai: AIClient
    workspace: AssemblyWorkspace  # 任务二台面模型 aggregate（已放置/占用/建图先验/板位姿裁决）
    evidence: EvidenceStore     # 证据落盘
    board_follow: BoardPoseFollower | None = None  # 板位姿跟随薄协调层（None=旧行为无触发器）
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
    async with self._event_lock:
        if self.state in _EXECUTING_STATES:
            fuzzy = fuzzy_match(text)
            if fuzzy == "stop":
                await self._handle_stop_locked()
            elif fuzzy == "reset":
                self._log("agent", "reset", "收到复位指令")
                task = self._active_task
                await self._cancel_current_task()
                # 打断播报（issue #340）：与语音复位同语义，清未播队列 + 掐在途
                await self.ctx.announcer.cancel()
                await self._reset_after_agent_event(task)
                self._active_task = None
                self._reset_round()
                self.state = AgentState.IDLE
                self._push_state()
            else:
                self._log("agent", "text_ignored", "任务执行中，忽略非停止/复位文字指令")
            return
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
    # 打断播报（issue #340）：清空未播队列 + 掐断在途，否则任务取消后残留播报
    # 会继续发声、与 stopped.wav 叠播
    await self.ctx.announcer.cancel()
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
        await self._handle_reset_locked(announce=True)

async def _handle_reset_locked(self, *, announce: bool) -> None:
    """复位收尾（需在 _event_lock 内调用）。语音与文字两条复位入口共用
    （issue #1019）；announce=True 播报"已复位"（仅语音路径）。"""
    self._log("agent", "reset", "收到复位指令")
    task = self._active_task
    await self._cancel_current_task()
    # 打断播报（issue #340）：清未播队列 + 掐在途，"已复位"不得排在预告/失败句之后
    await self.ctx.announcer.cancel()
    await self._reset_after_agent_event(task)  # 未连接时自动跳过
    self._active_task = None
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

**复位全链路**：语音/文字中的"复位"等关键词 → `fuzzy_match` 命中 `reset`（执行中）或
`judge_intent` 命中 `reset`（WAITING 状态）→ `handle_reset`（语音，播报）/
`_handle_reset_locked(announce=False)`（文字复位分支，不播报）→
取消当前后台任务 → `announcer.cancel()` 清未播队列并掐在途 → 机器人复位 → 重置任务完成标记与任务二工作区 →（语音路径）`announcer.announce_and_wait` 播报"已复位，可以重新开始" →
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
        # 异常路径必须有语音反馈（issue #206）：否则用户视角是"灵异卡死"
        try:
            await self.ctx.announcer.announce_and_wait("任务执行出错，已复位")
        except Exception as speak_exc:  # noqa: BLE001 - 播报失败不得阻塞复位
            self._log("agent", f"{task.name}_error_speak_failed", str(speak_exc))
        await self._recover_to_idle()
        return

    if success:
        if task.name == "task1":
            self.task1_done = True
        elif task.name == "task2":
            self.task2_done = True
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

> **实现演进说明（2026-10-01，同步 final 定型）**：本节代码块为早期形态——任务一不再自动开关灯光（灯光仅由前端手动控制，程序不自动开关，issue #794）；其余「拍照 → 场景识别 → 播报 → 回原点」流程与现行一致。现行实现以 `src/embodied_agent/agent/tasks/scene_task.py` 与 `src/embodied_agent/agent/AGENTS.md` 为准。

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
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_card_image("taskcard1", image_path)

        # 2. 大模型场景识别
        result = await ctx.ai.analyze_scene(image_path)
        ctx.evidence.save_ai_raw("scene", ctx.ai.model_name, result.raw)
        ctx.check_cancel()

        if not result.success:
            ctx.log("agent", "task1_ai_fail", "场景识别失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False

        # 3. 播报识别结果（任务一无后续运动，等播完保持现状语义）
        ctx.log("agent", "scene", result.description)
        await ctx.announcer.announce_and_wait(result.description)
        ctx.check_cancel()

        # 4. 完成：证据报告 + 任务完成提示 + 回原点
        ctx.evidence.save_report("task1", {
            "success": True,
            "duration_s": round(time.monotonic() - started, 2),
            "description": result.description,
        })
        await ctx.announcer.announce_file_and_wait(ctx.asset("task_done.wav"))
        await ctx.robot.go_home()
        return True
```

## 任务二：智能装配

> **实现演进说明（2026-10-01，同步 final 定型）**：本节代码块为总决赛精简适配前（building 时代）形态，正文保留作演进记录、不逐行重写；现行实现以 `src/embodied_agent/agent/AGENTS.md` 与 `agent/tasks/assembly/` 代码为准。主要差异：
>
> - **装配契约**：`AssemblyTask` 为扁平四字段（`seq`/`block_color`/`target_kind`/`target_color` + `raw_seq`，issue #1809）；`target_kind = tray`（入槽）/ `block`（叠放到已入槽承载方块），旧 3 键输出缺 `target_kind` 整体不可执行。
> - **执行模型**：逐条装配由 `AssemblyStepState` 驱动 `AssemblySequence`，分 `tray` 入槽与 `stack` 叠放（最多两层）两类显式动作序列（工包 E #1814），取代 `AssemblyStepExecutor.execute(step)` 单步形态。
> - **位置先验建档**：「3 点采样建图」术语已退役——建档为目标区主观察位单帧全六槽全检（#1944，与任务卡内容无关），默认站位常量 `DEFAULT_MAPPING_STATIONS` 已由 `DEFAULT_TRAY_MAPPING_STATION` 取代。
> - **观察站位**：站位清单配置化为 `observation_stations.json`（2 个固定主观察位，各挂 0~N 个子观察点）。
> - **异常恢复**：持块异常由 `AssemblyRecovery` 原位归还（放回抓取前位置与方向；归还不代表原装配指令完成）。
> - **灯光**：任务二不再自动开关灯光（同任务一，issue #794）。
> - **分句播报**：播报文案由 `TaskActivity.announcement_text()` 逐字锁定；叠放步分句为「放到 X 方块上」形态，不再统一是「放到 Y 托盘上」。

```python
# src/embodied_agent/agent/tasks/assembly/task.py
class AssemblyTaskRunner(BaseTask):
    name = "task2"

    async def start(self) -> bool:
        ctx = self.ctx
        started = time.monotonic()
        ctx.check_cancel()
        ctx.workspace.reset_game()      # 新一局：清空工作区（已放置/占用/建图先验）

        # 1. 拍任务卡2 + 大模型解析装配指令
        await self._goto_obs("task_card_obs")
        await ctx.robot.light(True)
        image_path = await ctx.vision.capture_task_card()
        await ctx.robot.light(False)
        ctx.check_cancel()

        if not image_path:
            ctx.log("agent", "task2_capture_fail", "任务卡拍照失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_card_image("taskcard2", image_path)

        result = await ctx.ai.parse_assembly(image_path)
        ctx.evidence.save_ai_raw("assembly", ctx.ai.model_name, result.raw)
        ctx.check_cancel()

        if not result.success:
            ctx.log("agent", "task2_ai_fail", f"指令解析失败: {result.error}")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_assembly(result.tasks, ctx.ai.model_name, result.raw)

        # 2. 开场总起句（issue #340）：与建图并行，无需收口
        opening = f"识别完成，我将执行以下装配指令，共 {len(result.tasks)} 步。"
        ctx.log("agent", "recap", opening)
        ctx.announcer.announce(opening)

        # 3. 可选：3 点采样建图（CAPTURE_POSITIONS=3），与总起句播报并行
        board_alignment = BoardAlignResult.NOOP
        if ctx.config.capture_positions == 3:
            await self._initial_mapping(result.tasks, motion=motion)
            ctx.check_cancel()
            board_alignment = await ctx.workspace.align_at_game_start()

        ctx.check_cancel()
        if board_alignment is BoardAlignResult.FAILED:
            # 板对齐失败句：第 6 条失败句，fire-and-forget（issue #340）
            ctx.announcer.announce("托盘位姿对齐失败，请检查目标区或重新学习补偿")

        # 4. 逐条执行装配
        total = len(result.tasks)
        done = 0
        skipped = 0
        for task in result.tasks:
            ctx.check_cancel()
            ok = await self.execute_one(task, total, motion=motion)
            if ok:
                done += 1
            else:
                skipped += 1

        # 5. 完成：证据报告 + 任务完成提示（与回原点并行） + 回原点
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
        ctx.announcer.announce_file(ctx.asset("task_done.wav"))
        await ctx.robot.go_home()
        return True
```

### 单条装配指令

```python
class AssemblyStepExecutor:
    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def execute(self, step: AssemblyTask, *, motion) -> AssemblyStepResult:
        """执行一次真实装配，不决定播报、继续或终止策略。"""
        ...
```

**关键设计点**：

- **小而深的共享接口**：`AssemblyStepExecutor.execute(step, motion=motion)` 内部完成托盘占用检查、两个观察位运动、开灯拍照、详细定位、板位姿跟随单口裁决、抓取、放置、异色复测和 `AssemblyWorkspace` 更新；调用方只收到包含失败枚举、三态确认和两次详细定位证据的 `AssemblyStepResult`。
- **台面模型统一归 `AssemblyWorkspace`**：已放置、占用、建图先验、框角建档、板位姿跟随裁决与提交顺序都在 `src/embodied_agent/agent/workspace.py` 内完成；`VisionService` 只观测，不持有任务状态。
- **板位姿跟随薄协调层**：`BoardPoseFollower.resolve(target_color, tray, selection)` 是无触发信号零观测开销的单口入口；触发后编排全板观测并交 `AssemblyWorkspace.follow_board` 裁决，调用方只消费「继续/中止 + 目标托盘」。
- **建图站位配置化**：`AssemblyPositionPriorBuilder.build(tasks, motion=motion, stations=...)` 接受 `MappingStation` 站位列表；默认 `DEFAULT_MAPPING_STATIONS` 保持现行 3 点采样行为，同标定属主站位经观察位 XY 补偿复用同一标定层。
- **正式任务拥有正式策略**：`AssemblyTaskRunner` 继续负责任务卡拍照、大模型解析、复述、可选三点建图、开局锚点比对、进度播报，以及可预期失败后“跳过并继续”的策略。
- **总起句 + 步首预告**：解析成功后先播总起句；每步执行前播分句"第 N 步，把 X 方块放到 Y 托盘上"；6 条分句与任务卡指令逐字对应，合计满足任务书"复述指令内容"要求。
- **失败句 fire-and-forget（含板对齐失败）**：托盘占用、方块缺失、托盘识别失败、板位姿跟随中止、放置异常、板对齐失败共 6 条失败句均 `announce` 入队即返，运动不等播报；Announcer FIFO 保证它们先于下一步预告句播完，不串台不盖播。
- **跳过已占用托盘**：通过 `AssemblyWorkspace.is_tray_occupied` 避免重复放置。
- **缺失方块跳过**：源区找不到对应颜色方块时语音说明并继续下一条。
- **三态放置确认**：异色通过 `vision.confirm_placed` 得到已确认/异常；同色在当前颜色检测信号下记为“不可判定”，机械臂放置命令正常完成后按完成处理且不播报异常。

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

def _log(self, module: str, action: str, data: str) -> None:
    self.ctx.log(module, action, data)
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
├── context.py            # AgentContext（服务对象注入与运行时状态）
├── evidence.py           # EvidenceStore 证据落盘
├── workspace.py          # AssemblyWorkspace：任务二台面模型 aggregate
└── tasks/
    ├── __init__.py
    ├── base.py           # BaseTask 抽象基类
    ├── scene_task.py     # SceneRecognitionTask
    ├── assembly/
    │   ├── task.py       # AssemblyTaskRunner：正式任务二策略
    │   ├── step.py       # AssemblyStepExecutor：正式任务二单步业务
    │   └── prior.py      # AssemblyPositionPriorBuilder + MappingStation：建图站位配置化
    └── board_follow.py   # BoardPoseFollower：板位姿跟随薄协调层（单口 resolve）
```
