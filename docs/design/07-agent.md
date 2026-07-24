# Agent 主控状态机详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。


## 概述

Agent 是整个系统的指挥中心，持有所有模块对象，严格按状态机执行任务。

**核心原则：严格执行，不跳步，不猜测。**

- 每一步都有明确的前置条件和完成标志
- 异常处理见 `docs/superpowers/specs/2026-07-20-embodied-agent-design.md` 第 13 章
- 任何未预期的错误 → 停止 → 复位 → 回到 IDLE

## Agent 持有的对象

```python
class AgentOrchestrator:
    def __init__(self, config, speech, vision, robot, ai, gui):
        self.config = config          # 配置
        self.speech = speech          # SpeechClient
        self.vision = vision          # VmClient
        self.robot = robot            # RobotClient
        self.ai = ai                  # AIClient
        self.gui = gui                # GuiServer（状态推送）

        self.state = AgentState.IDLE
        self.task1_done = False
        self.task2_done = False
        self.placed_blocks = {}       # {方块色: 托盘色} 消歧用
```

## 状态机

```
                    ┌─────────────────────────────────────┐
                    │                                     │
                    ▼                                     │
    ┌──────────────────────┐                             │
    │        IDLE          │ ← 等待唤醒                   │
    └──────────┬───────────┘                             │
               │ wakeup.detected                         │
               ▼                                         │
    ┌──────────────────────┐                             │
    │      WAITING         │ ← 等待语音指令               │
    └──────────┬───────────┘                             │
               │ asr.final → 意图判断                     │
               │                                         │
        ┌──────┼──────────┐                              │
        │      │          │                              │
        ▼      ▼          ▼                              │
   ┌────────┐┌────────┐┌────────┐                       │
   │ TASK1  ││ TASK2  ││  STOP  │──→ 复位 → IDLE ───────┘
   └───┬────┘└───┬────┘└────────┘
       │         │
       ▼         ▼
   ┌────────────────────┐
   │       DONE         │ ← 单任务完成，回 IDLE 等下一个
   └────────────────────┘
       │ 两个都完成
       ▼
   ┌────────────────────┐
   │     ALL_DONE       │ ← 播报"两个任务均已完成"
   └────────────────────┘

   任何状态 + 异常 → ERROR → 复位 → IDLE
```

## 状态定义

```python
class AgentState(Enum):
    IDLE = "idle"                   # 等待唤醒
    WAITING = "waiting"             # 已唤醒，等待语音指令
    EXECUTING_TASK1 = "task1"       # 执行场景识别
    EXECUTING_TASK2 = "task2"       # 执行智能装配
    ERROR = "error"                 # 异常，正在恢复
    ALL_DONE = "all_done"           # 两个任务都完成
```

## 主循环

```python
async def run(self):
    """Agent 主循环。"""
    self.speech.on_wakeup(self._on_wakeup)
    self.speech.on_asr_result(self._on_asr)
    self.gui.push_state(self.state)

    while True:
        await asyncio.sleep(0.1)
        # 事件驱动，不需要轮询逻辑
```

## 事件处理

### 唤醒

```python
async def _on_wakeup(self):
    if self.state != AgentState.IDLE:
        return  # 非 IDLE 状态忽略唤醒
    self.state = AgentState.WAITING
    self.gui.push_state(self.state)
    # 语音服务自动播放"我已就绪，请下达指令"并开始录音
    # Agent 不需要做任何事，等 asr.final
```

### ASR 结果 → 意图判断

```python
async def _on_asr(self, text: str):
    if self.state != AgentState.WAITING:
        return

    intent = judge_intent(text, self.ai)  # 大模型 → 模糊匹配 → unknown

    if intent == "task1":
        await self.speech.speak_file("start_task1.wav")
        await self.speech.wait_for_tts_done()
        await self.execute_task1()

    elif intent == "task2":
        await self.speech.speak_file("start_task2.wav")
        await self.speech.wait_for_tts_done()
        await self.execute_task2()

    elif intent == "stop":
        await self.handle_stop()

    else:  # unknown
        await self.speech.speak_file("not_clear.wav")
        # 什么都不做，回到 IDLE 等下次唤醒
        self.state = AgentState.IDLE
        self.gui.push_state(self.state)
```

## 任务一：场景识别

```python
async def execute_task1(self):
    self.state = AgentState.EXECUTING_TASK1
    self.gui.push_state(self.state)

    # 1. 移动到观察位
    self.robot.go_home()  # 拍照位就是 home

    # 2. 开光源
    self.robot.light_on()

    # 3. 拍照任务卡
    image_path = self.vision.capture_task_card()

    # 4. 关光源
    self.robot.light_off()

    # 5. 大模型识别场景（开启思考，≤40字描述）
    result = self.ai.analyze_scene(image_path)

    if not result.success:
        await self.speech.speak_file("card_failed.wav")
        await self._recover_to_idle()
        return

    # 6. TTS 播报场景描述
    await self.speech.speak(result.description)
    await self.speech.wait_for_tts_done()

    # 7. 完成
    self.task1_done = True
    await self.speech.speak_file("task_done.wav")
    await self._finish_task()
```

## 任务二：智能装配

```python
async def execute_task2(self):
    self.state = AgentState.EXECUTING_TASK2
    self.gui.push_state(self.state)

    # 1. 拍照任务卡2 + 大模型解析指令
    self.robot.light_on()
    image_path = self.vision.capture_task_card()
    self.robot.light_off()

    result = self.ai.parse_assembly(image_path)
    if not result.success:
        await self.speech.speak_file("card_failed.wav")
        await self._recover_to_idle()
        return

    # 2. 语音复述指令
    recap = self._build_recap_text(result.tasks)
    await self.speech.speak(recap)
    await self.speech.wait_for_tts_done()

    # 3. 逐条执行装配
    for task in result.tasks:
        success = await self._execute_one_pick_place(task)
        if not success:
            continue  # 跳过失败的，继续下一条

    # 4. 完成
    self.task2_done = True
    self.robot.go_home()
    await self.speech.speak_file("task_done.wav")
    await self._finish_task()
```

### 单次抓取放置

```python
async def _execute_one_pick_place(self, task: AssemblyTask) -> bool:
    """执行一条装配指令。返回是否成功。"""

    # 1. 检测源区方块（每次重新检测，裁判可能调整过）
    self.robot.light_on()
    blocks = self.vision.detect_block(task.block_color)
    self.robot.light_off()

    # 消歧：排除已放置位置附近的
    block = self._disambiguate_block(blocks, task.block_color)
    if block is None:
        await self.speech.speak(f"{task.block_color}方块缺失，跳过")
        await self.speech.wait_for_tts_done()
        return False

    # 2. 检测目标托盘
    self.robot.light_on()
    trays = self.vision.detect_tray(task.target_color)
    self.robot.light_off()

    tray = self._disambiguate_tray(trays, task.target_color)
    if tray is None:
        await self.speech.speak(f"{task.target_color}托盘识别失败，跳过")
        await self.speech.wait_for_tts_done()
        return False

    # 3. 坐标转换
    robot_pose = self.robot.get_pose()
    pick_pos = block.to_robot_coords(self.transformer, robot_pose)
    place_pos = tray.to_robot_coords(self.transformer, robot_pose)

    # 4. 运动序列
    safe_z = self.config.safe_height

    self.robot.move_joint(pick_pos[0], pick_pos[1], safe_z, *ORIENTATION)
    self.robot.descend(self.config.descend_distance)
    self.robot.grip()
    self.robot.ascend(self.config.descend_distance)

    self.robot.move_joint(place_pos[0], place_pos[1], safe_z, *ORIENTATION)
    self.robot.descend(self.config.descend_distance)
    self.robot.release()
    self.robot.ascend(self.config.descend_distance)

    # 5. 更新状态
    self.placed_blocks[task.block_color] = task.target_color
    self.gui.push_progress(task.seq, len(self.current_tasks))

    return True
```

## 停止处理

```python
async def handle_stop(self):
    """停止所有工作，机器人复位。"""
    self.robot.stop()
    self.robot.release()
    self.robot.light_off()
    self.robot.go_home()

    await self.speech.speak_file("stopped.wav")

    self.state = AgentState.IDLE
    self.gui.push_state(self.state)
```

## 异常恢复

```python
async def _recover_to_idle(self):
    """异常后恢复到 IDLE。详见 spec 第 13 章。"""
    self.robot.stop()
    self.robot.release()
    self.robot.light_off()
    self.robot.go_home()

    self.state = AgentState.IDLE
    self.gui.push_state(self.state)
```

## 任务完成判断

```python
async def _finish_task(self):
    """单任务完成后的判断。"""
    if self.task1_done and self.task2_done:
        await self.speech.speak_file("all_done.wav")
        self.state = AgentState.ALL_DONE
    else:
        self.state = AgentState.IDLE
    self.gui.push_state(self.state)
```

## 同色消歧逻辑

```python
def _disambiguate_block(self, objects: list[BlockObject], color: str) -> BlockObject | None:
    """从多个同色物体中选出源区的方块。"""
    if not objects:
        return None
    if len(objects) == 1:
        return objects[0]

    # 排除已知放置位置附近的（那是已放置的方块，不是源区的）
    candidates = []
    for obj in objects:
        near_placed = False
        for placed_color, tray_color in self.placed_blocks.items():
            # 如果这个物体在已放置托盘附近，排除
            # （需要托盘坐标缓存）
            pass
        if not near_placed:
            candidates.append(obj)

    return candidates[0] if candidates else objects[0]
```

## 与其他模块的调用关系

```
AgentOrchestrator
    │
    ├── speech.speak() / speak_file() / wait_for_tts_done()
    ├── speech.on_wakeup() / on_asr_result()
    │
    ├── ai.recognize_intent() / analyze_scene() / parse_assembly()
    │
    ├── vision.detect_block() / detect_tray() / capture_task_card()
    │
    ├── robot.move_joint() / descend() / ascend() / grip() / release()
    ├── robot.go_home() / stop() / get_pose() / light_on() / light_off()
    │
    └── gui.push_state() / push_progress() / push_log()
```

## 文件结构

```
src/embodied_agent/agent/
├── __init__.py
├── orchestrator.py       # AgentOrchestrator 主类
├── state.py              # AgentState 枚举
├── intent.py             # judge_intent + fuzzy_match
└── tasks.py              # AssemblyTask 等数据类
```

## 配置项

```env
# Agent 配置
AGENT_SAFE_HEIGHT=0.15
AGENT_DESCEND_DISTANCE=0.05
AGENT_TASK_TIMEOUT=300
```
