# 语音模块详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。


## 概述

语音模块（`src/embodied_agent/speech/`）**已实现且测试通过**，不需要修改。本文档设计的是：
1. Agent 端的 SpeechClient（轻量封装）
2. 语音 → 大模型意图判断 → 任务分发 的完整流程
3. 模糊匹配兜底 + 预合成语音回退
4. 任务执行中的 TTS 输出

## 不动的部分（已实现，不要乱动）

| 功能 | 状态 | 说明 |
|------|------|------|
| 唤醒词检测 | ✅ | Azure Keyword，"小具同学" |
| VAD 语音活动检测 | ✅ | Silero ONNX |
| ASR 语音转文字 | ✅ | Qwen3-ASR，CUDA，空闲自动释放显存 |
| TTS 文字转语音 | ✅ | Piper ONNX |
| 音频流 | ✅ | 已修复卡顿/延迟 bug |
| 显存管理 | ✅ | ASR 空闲 2s 自动 unload |
| EAI_BOX 桥接 | ✅ | 纯音频 I/O |

## 语音交互完整流程

```
用户说"小具同学"
    │
    ▼
[PC 语音服务] 唤醒检测 → 播放预合成回复"我已就绪，请下达指令"
    │
    ▼
[PC 语音服务] 自动录音 → VAD → ASR → 推送 asr.final {text: "启动装配任务"}
    │
    ▼
[Agent] 收到 asr.final
    │
    ▼
[Agent → AI] 发送 text 给大模型做意图判断
    │
    ├── 大模型输出 "1" → 任务一（场景识别）
    ├── 大模型输出 "2" → 任务二（智能装配）
    ├── 大模型输出 "0" → 停止/取消
    └── 大模型输出无法解析 → 模糊匹配兜底
                              │
                              ├── 匹配成功 → 执行对应任务
                              └── 匹配失败 → 播放"小具没有听清楚，请再讲一遍"
                                             → 什么都不做，回到等待状态
```

## 意图判断（三分类）

### 大模型 Prompt

```
你是一个语音指令分类器。用户通过语音下达指令，你需要判断其意图。

判断规则：
- 任务一（场景识别）：包含"场景""识别""任务一""任务1""拍照""看看""观察""描述"等
- 任务二（智能装配）：包含"装配""组装""任务二""任务2""放置""抓取""方块""开始执行"等
- 停止：包含"停止""停下""取消""不做了""暂停""终止""别动了""紧急停止"等

思考要求：
- 简短思考（一句话说明判断依据）
- 考虑语音识别可能的错别字（如"装佩"→"装配"，"停子"→"停止"）
- 考虑口语化表达（如"不干了""算了""别弄了"都算停止）

最终输出：只输出一个数字（0、1 或 2），不要输出其他任何内容。
0 = 停止
1 = 任务一
2 = 任务二

用户输入: {text}
```

### 输出解析

```python
def parse_intent(ai_output: str) -> str:
    """解析大模型输出为意图。"""
    content = ai_output.strip()
    # 取最后一个数字（思考后的最终答案）
    for char in reversed(content):
        if char in "012":
            return {"0": "stop", "1": "task1", "2": "task2"}[char]
    return "unknown"
```

### 模糊匹配兜底

当大模型输出无法解析（`unknown`）时，用关键词模糊匹配：

```python
FUZZY_RULES = {
    "task1": ["场景", "识别", "任务一", "任务1", "拍照", "看看", "观察", "描述"],
    "task2": ["装配", "组装", "任务二", "任务2", "放置", "抓取", "方块", "开始"],
    "stop": ["停止", "停下", "取消", "不做", "暂停", "终止", "别动", "算了", "停"],
}

def fuzzy_match(text: str) -> str:
    """关键词模糊匹配。返回 "task1"|"task2"|"stop"|"unknown"。"""
    for intent, keywords in FUZZY_RULES.items():
        for kw in keywords:
            if kw in text:
                return intent
    return "unknown"
```

### 完整判断链

```python
def judge_intent(text: str, ai_client: AIClient) -> str:
    """意图判断：大模型 → 模糊匹配 → unknown。"""
    # 第一层：大模型
    try:
        output = ai_client.recognize_intent(text)
        intent = parse_intent(output)
        if intent != "unknown":
            return intent
    except Exception:
        pass

    # 第二层：模糊匹配兜底
    intent = fuzzy_match(text)
    if intent != "unknown":
        return intent

    # 第三层：彻底失败
    return "unknown"
```

## 停止指令处理

当意图判断为 `stop` 时，Agent 执行：

```python
async def handle_stop(self):
    """停止所有工作，机器人复位。"""
    # 1. 停止当前任务（如果在执行中）
    self.current_task = None

    # 2. 机器人急停 + 释放吸盘 + 回原点
    self.robot.stop()
    self.robot.release()
    self.robot.go_home()

    # 3. 关闭光源
    self.robot.light_off()

    # 4. 语音确认
    self.speech.speak("已停止，机器人已复位")

    # 5. 回到 IDLE 等待状态
    self.state = AgentState.IDLE
```

## 任务启动播报

识别到任务后，先播报再执行：

```python
if intent == "task1":
    self.speech.speak("开始执行场景识别任务")
    # 等 tts.finished 事件
    await self.execute_task1()

elif intent == "task2":
    self.speech.speak("开始执行智能装配任务")
    await self.execute_task2()
```

## 任务执行中的 TTS

任务执行过程中，大模型会生成需要播报的内容：

| 场景 | TTS 内容 | 触发时机 |
|------|----------|----------|
| 任务卡2 复述 | "我将执行以下装配指令：第一步..." | 指令解析完成后 |
| 方块缺失 | "红色方块缺失，跳过" | 检测不到方块时 |
| 放置异常 | "绿色方块放置异常，跳过" | 放置确认失败时 |
| 任务完成 | "任务已完成" | 单个任务结束 |
| 全部完成 | "两个任务均已完成" | 两个任务都结束 |
| 识别失败 | "任务卡识别失败，请确认任务卡位置" | 大模型无法识别 |
| 没听清 | "小具没有听清楚，请再讲一遍" | 意图判断彻底失败 |

**预合成语音**：高频固定语句（如"我已就绪，请下达指令""小具没有听清楚，请再讲一遍"）提前合成为 WAV 文件，避免实时 TTS 延迟。其他动态内容用实时 TTS。

## SpeechClient — Agent 端封装

```python
class SpeechClient:
    """Agent 端的语音交互客户端。
    
    连接 PC 语音服务的 /v1/events 和 /v1/tts。
    语音服务本身已实现，此类只是 Agent 的调用入口。
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8765"):
        """base_url 从 config 读取。"""

    # ─── 连接 ───

    async def connect(self) -> bool:
        """连接 /v1/events WebSocket，开始监听事件。"""

    async def disconnect(self):
        """断开连接。"""

    @property
    def is_connected(self) -> bool:
        """是否已连接。"""

    # ─── 输出（让机器人说话） ───

    async def speak(self, text: str) -> None:
        """POST /v1/tts，让机器人播报文本。"""

    async def speak_file(self, wav_path: str) -> None:
        """播放预合成的 WAV 文件（低延迟）。"""

    async def cancel_speak(self) -> None:
        """打断当前播报。"""

    # ─── 输入（监听事件） ───

    def on_wakeup(self, callback: Callable) -> None:
        """注册唤醒回调。收到 wakeup.detected 时触发。"""

    def on_asr_result(self, callback: Callable[[str], None]) -> None:
        """注册 ASR 结果回调。收到 asr.final 时触发，参数为识别文本。"""

    def on_tts_finished(self, callback: Callable) -> None:
        """注册播报完成回调。"""

    # ─── 等待 ───

    async def wait_for_asr(self, timeout: float = 30.0) -> str | None:
        """等待下一次 ASR 结果。超时返回 None。"""

    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool:
        """等待当前播报完成。"""
```

## 预合成语音文件

```
assets/speech/
├── wakeup_reply.wav          # "我已就绪，请下达指令"（已有）
├── not_clear.wav             # "小具没有听清楚，请再讲一遍"
├── start_task1.wav           # "开始执行场景识别任务"
├── start_task2.wav           # "开始执行智能装配任务"
├── task_done.wav             # "任务已完成"
├── all_done.wav              # "两个任务均已完成"
├── stopped.wav               # "已停止，机器人已复位"
└── card_failed.wav           # "任务卡识别失败，请确认任务卡位置"
```

## 配置项

```env
# 语音配置（Agent 端）
SPEECH_SERVICE_URL=http://127.0.0.1:8765
SPEECH_ASSETS_DIR=./assets/speech
```

## 文件结构

```
src/embodied_agent/speech/
├── __init__.py               # 已有，不动
├── audio_io.py               # 已有，不动
├── config.py                 # 已有，不动
├── eai_bridge.py             # 已有，不动
├── pc_service.py             # 已有，不动
├── protocol.py               # 已有，不动
├── session.py                # 已有，不动
├── vad.py                    # 已有，不动
├── engines/                  # 已有，不动
└── client.py                 # 新增：SpeechClient（Agent 端封装）
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 | `speech.on_asr_result(cb)` | 监听用户语音指令 |
| Agent 主控 | `speech.speak(text)` | 任务中播报动态内容 |
| Agent 主控 | `speech.speak_file(path)` | 播放预合成固定语句 |
| Agent 主控 | `speech.wait_for_tts_done()` | 等播报完再执行下一步 |
| Agent 主控 | `speech.cancel_speak()` | 紧急打断播报 |
| AI 模块 | 接收 ASR 文本做意图判断 | `judge_intent(text, ai_client)` |
