# EAI_BOX 语音服务技术文档

> ## ⚠️ 本文档与实际代码脱轨——请以代码为准
>
> **本文档与实际代码脱轨。本文档与实际代码脱轨。本文档与实际代码脱轨。**
>
> 本文档写于 2026-07-21，基于当时的 `aubo_dev` 代码分析。此后代码持续演进，下列内容已与实际不符，阅读时务必以 `aubo_app/adapters/speech/` 实际源码为准：
>
> 1. **ASR 推理设备**：本文档写"CPU（ARM A76AE 8 核）、`ASR_PROVIDER=cpu`"，实际代码已为 ASR 增加 GPU 显存管理——闲置约 2 秒即自动卸载、归还显存，支持 GPU provider。本文档未覆盖任何 GPU/显存内容。
> 2. **VAD 抑制**：实际代码有"唤醒应答播放期间抑制 VAD，避免回声被识别为命令"机制，本文档第 4 节未提及。
> 3. **唤醒词**：本文档 3.6 节称赛事要求"小具同学"待更新，实际代码仍是 Azure Keyword + `wakeup_xiaoyitx.table`，识别"小e同学"系列，**未替换**。
> 4. **提示音/重试/监听**：代码有 `cue_waiting/record_start/record_end` 三段提示音、唤醒后最多 2 次录音重试、`wakeup_monitor` 持续监听线程、capture status 回调，本文档未完整覆盖。
> 5. **部署**：实际已有 SSH 一键远程部署脚本，本文档第 10 节部署部分未提及。
>
> 如需最新实现，请直接阅读源码，**不要依据本文档做集成判断**。

> **适用设备**：黑芝麻智能 BST Aura NX-5000-D（EA1-BOX01）  
> **操作系统**：Ubuntu Linux (aarch64)  
> **Python 版本**：3.10  
> **服务端口**：8765  
> **最后更新**：2026-07-21  
> **来源**：`aubo_dev` 仓库实际代码分析

---

## 目录

1. [系统概述](#1-系统概述)
2. [技术栈总览](#2-技术栈总览)
3. [唤醒词检测](#3-唤醒词检测)
4. [语音活动检测 (VAD)](#4-语音活动检测-vad)
5. [语音识别 (ASR)](#5-语音识别-asr)
6. [语音合成 (TTS)](#6-语音合成-tts)
7. [HTTP/WS API 接口规范](#7-httpws-api-接口规范)
8. [WebSocket 事件协议](#8-websocket-事件协议)
9. [模型资源与依赖](#9-模型资源与依赖)
10. [部署与启动](#10-部署与启动)
11. [环境变量配置](#11-环境变量配置)
12. [PC 端集成指南](#12-pc-端集成指南)

---

## 1. 系统概述

EAI_BOX 语音服务是一个运行在 ARM 边缘计算平台上的独立 HTTP/WebSocket 服务，负责所有语音相关的处理：

- **唤醒词检测**：持续监听麦克风，识别唤醒词
- **语音活动检测**：判断用户何时开始/停止说话
- **语音识别**：将语音转为文本（完全离线）
- **语音合成**：将文本转为语音播放（支持离线/在线）

**职责边界**（严格限制）：

| 语音服务负责 | 语音服务不负责 |
|-------------|---------------|
| 唤醒词检测 | 生成 TaskJSON |
| VAD 语音活动检测 | 控制机器人 |
| 录音 | 写入主证据文件 |
| ASR 语音转文字 | 任务调度 |
| TTS 文字转语音播放 | 视觉处理 |
| 音频资源管理 | 大模型调用 |

PC 主控通过 HTTP/WS 协议调用语音服务，语音服务不感知上层业务逻辑。

---

## 2. 技术栈总览

```
┌─────────────────────────────────────────────────────────────────┐
│                    EAI_BOX 语音服务技术栈                         │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  唤醒词检测层                                             │   │
│  │  Azure Cognitive Services Speech SDK                     │   │
│  │  模型: wakeup_xiaoyitx.table (Azure Keyword Model)       │   │
│  │  方式: KeywordRecognizer.recognize_once_async()          │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  语音活动检测层 (VAD)                                     │   │
│  │  Silero VAD (ONNX Runtime)                               │   │
│  │  模型: silero_vad.onnx                                   │   │
│  │  采样率: 16kHz, chunk: 100ms, 阈值: 0.5                  │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  语音识别层 (ASR)                                         │   │
│  │  Qwen3-ASR (sherpa-onnx)                                 │   │
│  │  模型: conv_frontend.onnx + encoder.int8.onnx            │   │
│  │        + decoder.int8.onnx + tokenizer/                   │   │
│  │  解码: greedy_search, 2线程, CPU                          │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  语音合成层 (TTS)                                         │   │
│  │  主: Piper TTS (ONNX, 离线)                              │   │
│  │  备: Edge TTS (微软在线服务)                              │   │
│  │  播放: aplay / ffplay / mpv / play                       │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  服务层                                                   │   │
│  │  Python ThreadingHTTPServer + 手写 WebSocket (RFC 6455)   │   │
│  │  端口: 8765                                               │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
│  ┌─────────────────────────────────────────────────────────┐   │
│  │  音频 I/O 层                                              │   │
│  │  录音: sounddevice (PortAudio)                            │   │
│  │  格式: 16-bit PCM int16, mono, 16kHz                     │   │
│  └─────────────────────────────────────────────────────────┘   │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

**核心 Python 依赖**：

| 包名 | 版本要求 | 用途 |
|------|----------|------|
| `azure-cognitiveservices-speech` | ≥1.30 | 唤醒词检测 |
| `sherpa-onnx` | ≥1.10 | ASR 离线推理 |
| `onnxruntime` | ≥1.15 | VAD 模型推理 |
| `piper-tts` | ≥1.2 | TTS 离线合成 |
| `edge-tts` | ≥6.1 | TTS 在线备用 |
| `sounddevice` | ≥0.4 | 麦克风录音 |
| `numpy` | ≥1.24 | 音频数据处理 |

---

## 3. 唤醒词检测

### 3.1 技术原理

使用 Azure Cognitive Services Speech SDK 的 **Keyword Recognition** 功能。该功能基于预训练的关键词模型文件（`.table`），在本地进行推理，**不需要网络连接**。

### 3.2 模型文件

- 文件：`resources/wakeup_xiaoyitx.table`
- 格式：Azure Keyword Recognition Model（二进制）
- 训练平台：Azure Speech Studio（https://speech.microsoft.com）
- 当前识别词：`"小e同学"` 及其变体

### 3.3 代码实现

```python
import azure.cognitiveservices.speech as speechsdk

# 加载关键词模型
model = speechsdk.KeywordRecognitionModel(filename="resources/wakeup_xiaoyitx.table")

# 创建关键词识别器
recognizer = speechsdk.KeywordRecognizer()

# 阻塞式识别（在独立线程中运行）
result = recognizer.recognize_once_async(model).get()

# 判断结果
if result.reason == speechsdk.ResultReason.RecognizedKeyword:
    # 检测到唤醒词
    pass
```

### 3.4 唤醒词别名（代码中的后处理）

```python
_WAKEUP_ALIASES = ("小e同学", "小艺同学", "小易同学", "小e", "小艺", "小易")
```

唤醒后，ASR 识别的文本可能包含唤醒词前缀（如"小e同学启动场景识别"），系统通过正则表达式去除前缀：

```python
_WAKEUP_PREFIX_PATTERN = re.compile(
    r"^(小e同学|小艺同学|小易同学|小e|小艺|小易)[，,、\s]*",
    re.IGNORECASE
)
clean_text = _WAKEUP_PREFIX_PATTERN.sub("", raw_text)
```

### 3.5 唤醒流程时序

```
[持续循环]
    │
    ├─ KeywordRecognizer.recognize_once_async(model)
    │   └─ 阻塞等待，超时 30s（AUBO_SPEECH_WAKEUP_TIMEOUT_S）
    │
    ├─ 超时 → 重新开始监听
    │
    └─ 检测到唤醒词
        ├─ 播放提示音 (ding-126626.mp3)
        ├─ 生成 session_id (uuid4)
        ├─ 推送 WebSocket 事件: wakeup.detected
        ├─ 开始 VAD 录音流程
        └─ 等待用户说话...
```

### 3.6 赛事适配说明

| 项目 | 当前状态 | 赛事要求 |
|------|----------|----------|
| 唤醒词 | "小e同学" | **"小具同学"** |
| 模型文件 | `wakeup_xiaoyitx.table` | 需更新为"小具同学"模型 |
| 唤醒响应 | 由 PC 端 TTS 播报 | "我已就绪，请下达指令" |

> **重要**：需要在 Azure Speech Studio 中重新训练"小具同学"关键词模型，导出为 `.table` 文件替换现有模型。或者确认官方是否已提供更新后的模型。

---

## 4. 语音活动检测 (VAD)

### 4.1 技术原理

使用 **Silero VAD** 模型（ONNX 格式），通过 ONNX Runtime 在 CPU 上推理。判断音频流中哪些片段包含人声。

### 4.2 模型文件

- 文件：`resources/silero_vad.onnx`
- 输入：16kHz 单声道 PCM 音频 chunk（100ms = 1600 samples）
- 输出：语音概率值 [0.0, 1.0]

### 4.3 参数配置

| 参数 | 默认值 | 环境变量 | 说明 |
|------|--------|----------|------|
| 采样率 | 16000 Hz | `AUBO_SPEECH_SAMPLE_RATE` | 固定 16kHz |
| chunk 大小 | 100 ms | `AUBO_SPEECH_CHUNK_MS` | 每帧 1600 samples |
| padding | 400 ms | `AUBO_SPEECH_PADDING_MS` | ring buffer 预填充 |
| 阈值 | 0.5 | `AUBO_SPEECH_VAD_THRESHOLD` | >0.5 判定为有语音 |
| 起始超时 | 5 s | `AUBO_SPEECH_START_TIMEOUT_S` | 唤醒后等待说话 |
| 最大录音 | 10 s | `AUBO_SPEECH_MAX_RECORD_SECONDS` | 单次最长录音 |

### 4.4 检测算法

```python
# Ring buffer 大小 = padding_ms / chunk_ms = 4 chunks
ring_buffer = deque(maxlen=4)

# 语音起始判定：ring buffer 中 >50% 帧为 voiced
if sum(is_voiced for chunk in ring_buffer) / len(ring_buffer) > 0.5:
    speech_started = True

# 语音结束判定：2× end_window 中 >90% 帧为 unvoiced
end_window = int(300 / chunk_ms)  # 300ms
if sum(not is_voiced for chunk in recent_chunks[-2*end_window:]) / (2*end_window) > 0.9:
    speech_ended = True
```

### 4.5 录音输出

- 格式：16-bit PCM int16，单声道
- 采样率：16kHz
- 包含 padding 前的音频（通过 ring buffer 保留）
- 输出为 numpy array，传递给 ASR 引擎

---

## 5. 语音识别 (ASR)

### 5.1 技术原理

使用 **Qwen3-ASR** 模型，通过 **sherpa-onnx** 框架进行完全离线的语音识别。不需要网络连接。

### 5.2 模型文件

```
MODELS/asr/
├── conv_frontend.onnx      # 卷积前端（特征提取）
├── encoder.int8.onnx       # 编码器（INT8 量化）
├── decoder.int8.onnx       # 解码器（INT8 量化）
└── tokenizer/              # 分词器
    ├── tokens.txt
    └── ...
```

### 5.3 初始化代码

```python
import sherpa_onnx

recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
    encoder="MODELS/asr/encoder.int8.onnx",
    decoder="MODELS/asr/decoder.int8.onnx",
    frontend="MODELS/asr/conv_frontend.onnx",
    tokens="MODELS/asr/tokenizer/tokens.txt",
    sample_rate=16000,
    feature_dim=128,
    decoding_method="greedy_search",
    num_threads=2,
    provider="cpu",
)
```

### 5.4 识别流程

```python
# 创建流
stream = recognizer.create_stream()

# 输入音频数据（VAD 输出的 numpy array）
stream.accept_waveform(sample_rate=16000, waveform=audio_data)

# 执行识别
recognizer.decode_stream(stream)

# 获取结果
text = stream.result.text  # 识别文本
```

### 5.5 性能参数

| 指标 | 数值 |
|------|------|
| 推理设备 | CPU（ARM A76AE 8核） |
| 线程数 | 2 |
| 量化精度 | INT8 |
| 最大音频长度 | 10 秒 |
| 典型延迟 | 1-3 秒（取决于音频长度） |
| 语言 | 中文（zh-CN） |

---

## 6. 语音合成 (TTS)

### 6.1 Piper TTS（主引擎，离线）

**技术原理**：基于 VITS 架构的神经网络 TTS，通过 ONNX Runtime 推理，完全离线运行。

**模型文件**：
- 中文：`MODELS/tts/zh/zh_CN-huayan-medium.onnx`（+ 对应 `.json` 配置文件）
- 英文：`MODELS/tts/en/en_US-libritts-high.onnx`（备用）

**合成参数**：

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `length_scale` | 1.05 | 语速（>1 更慢，<1 更快） |
| `noise_scale` | 0.6 | 音素时长噪声 |
| `noise_w` | 0.75 | 基频噪声 |

**合成代码**：

```python
from piper import PiperVoice

voice = PiperVoice.load(
    model_path="MODELS/tts/zh/zh_CN-huayan-medium.onnx",
    config_path="MODELS/tts/zh/zh_CN-huayan-medium.onnx.json",
)

# 合成 WAV
with wave.open(output_path, "wb") as wav_file:
    voice.synthesize(text, wav_file)
```

**输出格式**：WAV（PCM 16-bit, 22050Hz, mono）

### 6.2 Edge TTS（备用引擎，在线）

**技术原理**：调用微软 Edge 浏览器的在线 TTS 服务，需要网络连接。

```python
import edge_tts

communicate = edge_tts.Communicate(text, voice="zh-CN-XiaoxiaoNeural")
await communicate.save(output_path)  # 输出 MP3
```

**默认语音**：`zh-CN-XiaoxiaoNeural`（女声，自然流畅）

### 6.3 回退策略

```
尝试 Piper TTS
    │
    ├─ 成功 → 播放 WAV
    │
    └─ 失败（模型缺失/ONNX 错误）
        │
        ├─ 网络可用 → 尝试 Edge TTS → 播放 MP3
        │
        └─ 网络不可用 → TTS 失败，跳过播报（主流程不中断）
```

### 6.4 音频播放器

播放器按优先级自动检测：

| 优先级 | 播放器 | 支持格式 | 说明 |
|--------|--------|----------|------|
| 1 | `aplay` | WAV | ALSA 原生，延迟最低 |
| 2 | `ffplay` | WAV/MP3 | FFmpeg 播放器 |
| 3 | `mpv` | WAV/MP3 | 通用播放器 |
| 4 | `play` (SoX) | WAV/MP3 | Sound eXchange |

可通过 `AUBO_SPEECH_TTS_PLAYER` 环境变量强制指定。

### 6.5 打断机制

```python
import threading

cancel_event = threading.Event()

def play_audio(path):
    process = subprocess.Popen(["aplay", path])
    # 等待播放完成或被取消
    while process.poll() is None:
        if cancel_event.is_set():
            process.terminate()
            return "cancelled"
        time.sleep(0.05)
    return "finished"

def cancel_tts():
    cancel_event.set()
```

**打断触发条件**（`interrupt_policy: "cancel_on_wakeup"`）：
- TTS 播放期间检测到唤醒词 → 立即停止播放
- PC 端调用 `POST /v1/tts/cancel` → 立即停止播放

---

## 7. HTTP/WS API 接口规范

### 7.1 服务发现

#### `GET /health`

**请求**：无参数

**响应**：
```json
{
  "ready": true,
  "service": "arm_speech_service",
  "version": "m28-4-real",
  "provider": "real"
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `ready` | bool | 服务是否就绪（模型加载完成、音频设备可用） |
| `service` | string | 服务名称 |
| `version` | string | 版本标识 |
| `provider` | string | `mock` 或 `real` |

### 7.2 语音识别

#### `POST /v1/asr`

**请求体**：
```json
{
  "request_id": "uuid-string",
  "mode": "live_capture",
  "wakeup_required": true,
  "prewoken": false,
  "wakeup_timeout_s": 30.0,
  "start_timeout_s": 5.0,
  "max_record_seconds": 10.0,
  "vad_threshold": 0.5,
  "language": "zh-CN",
  "context": {}
}
```

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `request_id` | string | 是 | — | 请求唯一标识 |
| `mode` | string | 是 | — | 固定 `"live_capture"` |
| `wakeup_required` | bool | 否 | `true` | 是否需要先等待唤醒词 |
| `prewoken` | bool | 否 | `false` | 是否已预唤醒（PC 已通过 WS 收到 wakeup 事件） |
| `wakeup_timeout_s` | float | 否 | `30.0` | 等待唤醒词超时 |
| `start_timeout_s` | float | 否 | `5.0` | 唤醒后等待说话超时 |
| `max_record_seconds` | float | 否 | `10.0` | 最大录音时长 |
| `vad_threshold` | float | 否 | `0.5` | VAD 阈值 |
| `language` | string | 否 | `"zh-CN"` | 语言 |
| `context` | object | 否 | `{}` | 透传上下文 |

**成功响应**：
```json
{
  "ok": true,
  "error_code": "OK",
  "message": "asr ok",
  "result_digest": {
    "tool_name": "asr",
    "summary": "asr ok",
    "instruction": "启动场景识别",
    "asr_source": "arm_speech_service",
    "input_mode": "live_capture",
    "wakeup_source": "azure_keyword",
    "sample_rate": 16000,
    "record_seconds": 2.34
  }
}
```

**失败响应**：
```json
{
  "ok": false,
  "error_code": "ASR_TIMEOUT",
  "message": "no valid speech detected before timeout",
  "retryable": true,
  "result_digest": {
    "tool_name": "asr",
    "summary": "no valid speech detected before timeout",
    "asr_source": "arm_speech_service",
    "input_mode": "live_capture"
  }
}
```

### 7.3 语音合成

#### `POST /v1/tts`

**请求体**：
```json
{
  "request_id": "uuid-string",
  "text": "我已就绪，请下达指令",
  "backend": "piper",
  "voice": "default",
  "interrupt_policy": "cancel_on_wakeup",
  "context": {}
}
```

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|------|------|------|--------|------|
| `request_id` | string | 是 | — | 请求唯一标识 |
| `text` | string | 是 | — | 要播报的文本 |
| `backend` | string | 否 | `"piper"` | TTS 引擎：`piper` / `edge_tts` |
| `voice` | string | 否 | `"default"` | 语音选择 |
| `interrupt_policy` | string | 否 | `"cancel_on_wakeup"` | 打断策略 |
| `context` | object | 否 | `{}` | 透传上下文 |

**成功响应**：
```json
{
  "ok": true,
  "error_code": "OK",
  "message": "tts ok",
  "result_digest": {
    "tool_name": "tts",
    "summary": "tts ok",
    "spoken_text": "我已就绪，请下达指令",
    "tts_source": "arm_speech_service",
    "tts_backend": "piper",
    "tts_voice": "default",
    "duration_ms": 1850
  }
}
```

### 7.4 取消播报

#### `POST /v1/tts/cancel`

**请求体**：
```json
{
  "request_id": "uuid-string",
  "cancel_source": "pc_client"
}
```

**响应**：
```json
{
  "ok": true,
  "message": "tts cancel accepted"
}
```

---

## 8. WebSocket 事件协议

### 8.1 连接

**端点**：`ws://<host>:8765/v1/events`

**握手**：标准 RFC 6455 WebSocket 握手（`Sec-WebSocket-Key` → `Sec-WebSocket-Accept`）

**帧格式**：服务端发送未掩码文本帧（opcode `0x81`），内容为 JSON 字符串

### 8.2 事件类型

#### `wakeup.detected`

```json
{
  "event": "wakeup.detected",
  "session_id": "uuid",
  "wakeup_source": "azure_keyword",
  "timestamp": "2026-07-21T14:30:01.123Z"
}
```

#### `asr.final`

```json
{
  "event": "asr.final",
  "session_id": "uuid",
  "text": "启动场景识别",
  "input_mode": "live_capture",
  "record_seconds": 2.34,
  "sample_rate": 16000,
  "timestamp": "2026-07-21T14:30:04.456Z"
}
```

#### `asr.failed`

```json
{
  "event": "asr.failed",
  "session_id": "uuid",
  "error_code": "ASR_TIMEOUT",
  "message": "no valid speech detected before timeout",
  "retryable": true,
  "timestamp": "2026-07-21T14:30:35.000Z"
}
```

#### `tts.started`

```json
{
  "event": "tts.started",
  "session_id": "uuid",
  "text": "我已就绪，请下达指令",
  "backend": "piper",
  "voice": "default",
  "timestamp": "2026-07-21T14:30:01.500Z"
}
```

#### `tts.finished`

```json
{
  "event": "tts.finished",
  "session_id": "uuid",
  "text": "我已就绪，请下达指令",
  "backend": "piper",
  "voice": "default",
  "duration_ms": 1850,
  "timestamp": "2026-07-21T14:30:03.350Z"
}
```

#### `tts.cancelled`

```json
{
  "event": "tts.cancelled",
  "session_id": "uuid",
  "text": "场景识别完成...",
  "cancel_source": "wakeup",
  "timestamp": "2026-07-21T14:30:02.100Z"
}
```

### 8.3 事件时间戳

所有事件时间戳统一使用 **ISO 8601** 格式字符串，精确到毫秒。

---

## 9. 模型资源与依赖

### 9.1 文件清单

```
aubo_dev/
├── resources/
│   ├── wakeup_xiaoyitx.table          # Azure 唤醒词模型 (~50KB)
│   ├── silero_vad.onnx                # Silero VAD 模型 (~2MB)
│   ├── start.wav                      # 开始提示音
│   ├── end.wav                        # 结束提示音
│   └── ding-126626.mp3               # 唤醒提示音
├── MODELS/
│   ├── asr/
│   │   ├── conv_frontend.onnx         # ASR 卷积前端 (~30MB)
│   │   ├── encoder.int8.onnx          # ASR 编码器 INT8 (~80MB)
│   │   ├── decoder.int8.onnx          # ASR 解码器 INT8 (~20MB)
│   │   └── tokenizer/                 # 分词器文件
│   │       ├── tokens.txt
│   │       └── ...
│   └── tts/
│       ├── zh/
│       │   ├── zh_CN-huayan-medium.onnx       # Piper 中文模型 (~60MB)
│       │   └── zh_CN-huayan-medium.onnx.json  # 模型配置
│       └── en/
│           ├── en_US-libritts-high.onnx        # Piper 英文模型 (~100MB)
│           └── en_US-libritts-high.onnx.json
└── tools/
    └── arm_speech_service/
        └── server.py                  # 语音服务主程序
```

### 9.2 磁盘空间

| 组件 | 大小 |
|------|------|
| 唤醒词模型 | ~50 KB |
| VAD 模型 | ~2 MB |
| ASR 模型（全部） | ~130 MB |
| TTS 中文模型 | ~60 MB |
| TTS 英文模型 | ~100 MB |
| **总计** | **~300 MB** |

### 9.3 运行时内存

| 组件 | 内存占用 |
|------|----------|
| Azure Speech SDK | ~50 MB |
| Silero VAD (ONNX) | ~10 MB |
| Qwen3-ASR (sherpa-onnx) | ~200 MB |
| Piper TTS (ONNX) | ~100 MB |
| Python 服务进程 | ~50 MB |
| **总计** | **~400 MB** |

EAI_BOX 有 16GB LPDDR5 内存，资源充裕。

---

## 10. 部署与启动

### 10.1 一键启动（推荐）

EAI_BOX 桌面上有"ARM语音服务"图标（耳机图标），双击即可启动。

### 10.2 手动启动

```bash
# SSH 登录 EAI_BOX
ssh root@<arm-ip>
# 密码: bst2025

# 进入工作目录
cd /home/ubuntu/aubo_dev

# 激活虚拟环境
source .venv/bin/activate

# 启动语音服务（real 模式，绑定所有网卡）
python3 tools/arm_speech_service/server.py --provider real --host 0.0.0.0 --port 8765
```

**启动成功输出**：
```
ARM speech real service listening on http://0.0.0.0:8765
```

### 10.3 启动参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--provider` | `mock` | `mock`（测试）或 `real`（真实语音链路） |
| `--host` | `127.0.0.1` | 绑定地址（**必须 `0.0.0.0` 才能局域网访问**） |
| `--port` | `8765` | 监听端口 |
| `--asr-text` | — | 强制返回固定 ASR 文本（调试用） |

### 10.4 环境检查

启动前确认：

```bash
# 检查 Python 依赖
python3 -c "import azure.cognitiveservices.speech; print('Azure OK')"
python3 -c "import sherpa_onnx; print('sherpa-onnx OK')"
python3 -c "import piper; print('Piper OK')"
python3 -c "import sounddevice; print('sounddevice OK')"

# 检查音频设备
python3 -c "import sounddevice; print(sounddevice.query_devices())"

# 检查模型文件
ls MODELS/asr/encoder.int8.onnx
ls MODELS/tts/zh/zh_CN-huayan-medium.onnx
ls resources/wakeup_xiaoyitx.table
ls resources/silero_vad.onnx
```

### 10.5 缺失依赖安装

```bash
source .venv/bin/activate
uv pip install sounddevice sherpa-onnx piper-tts edge-tts numpy onnxruntime
```

---

## 11. 环境变量配置

| 环境变量 | 默认值 | 说明 |
|----------|--------|------|
| `AUBO_SPEECH_KEYWORD_MODEL` | `resources/wakeup_xiaoyitx.table` | 唤醒词模型路径 |
| `AUBO_SPEECH_VAD_MODEL` | `resources/silero_vad.onnx` | VAD 模型路径 |
| `AUBO_SPEECH_ASR_MODEL_DIR` | `MODELS/asr` | ASR 模型目录 |
| `AUBO_SPEECH_SAMPLE_RATE` | `16000` | 采样率 (Hz) |
| `AUBO_SPEECH_CHUNK_MS` | `100` | VAD chunk 大小 (ms) |
| `AUBO_SPEECH_PADDING_MS` | `400` | VAD padding (ms) |
| `AUBO_SPEECH_WAKEUP_TIMEOUT_S` | `30` | 唤醒超时 (s) |
| `AUBO_SPEECH_START_TIMEOUT_S` | `5` | 说话起始超时 (s) |
| `AUBO_SPEECH_MAX_RECORD_SECONDS` | `10` | 最大录音时长 (s) |
| `AUBO_SPEECH_VAD_THRESHOLD` | `0.5` | VAD 阈值 |
| `AUBO_SPEECH_ASR_NUM_THREADS` | `2` | ASR 推理线程数 |
| `AUBO_SPEECH_ASR_PROVIDER` | `cpu` | ASR 推理设备 |
| `AUBO_SPEECH_TTS_BACKEND` | `piper` | TTS 引擎 |
| `AUBO_SPEECH_TTS_VOICE` | `""` | TTS 语音覆盖 |
| `AUBO_SPEECH_TTS_PIPER_MODEL` | 自动检测 | Piper 模型路径 |
| `AUBO_SPEECH_TTS_PIPER_LENGTH_SCALE` | `1.05` | Piper 语速 |
| `AUBO_SPEECH_TTS_PIPER_NOISE_SCALE` | `0.6` | Piper 噪声 |
| `AUBO_SPEECH_TTS_PIPER_NOISE_W` | `0.75` | Piper 基频噪声 |
| `AUBO_SPEECH_TTS_PLAYER` | 自动检测 | 音频播放器 |
| `AUBO_ARM_SPEECH_BASE_URL` | `http://127.0.0.1:8765` | 服务 base URL |
| `AUBO_ARM_SPEECH_EVENTS_URL` | 自动推导 | WebSocket URL |
| `AUBO_ARM_SPEECH_TIMEOUT_S` | `5.0` | HTTP 超时 |

---

## 12. PC 端集成指南

### 12.1 连接验证

```bash
# 测试服务可达
curl --noproxy '*' -sS http://<arm-ip>:8765/health | jq .

# 预期输出
# {"ready": true, "service": "arm_speech_service", "version": "...", "provider": "real"}
```

### 12.2 ASR 调用示例（Python）

```python
import httpx

async def call_asr(arm_url: str, prewoken: bool = False) -> dict:
    payload = {
        "request_id": str(uuid4()),
        "mode": "live_capture",
        "wakeup_required": not prewoken,
        "prewoken": prewoken,
        "wakeup_timeout_s": 30.0,
        "start_timeout_s": 5.0,
        "max_record_seconds": 10.0,
        "vad_threshold": 0.5,
        "language": "zh-CN",
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(f"{arm_url}/v1/asr", json=payload)
        return resp.json()
```

### 12.3 TTS 调用示例（Python）

```python
async def call_tts(arm_url: str, text: str) -> dict:
    payload = {
        "request_id": str(uuid4()),
        "text": text,
        "backend": "piper",
        "voice": "default",
        "interrupt_policy": "cancel_on_wakeup",
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(f"{arm_url}/v1/tts", json=payload)
        return resp.json()
```

### 12.4 WebSocket 事件监听（Python）

```python
import asyncio
import websockets
import json

async def listen_events(events_url: str, on_wakeup, on_asr_final):
    async with websockets.connect(events_url) as ws:
        async for message in ws:
            event = json.loads(message)
            if event["event"] == "wakeup.detected":
                await on_wakeup(event)
            elif event["event"] == "asr.final":
                await on_asr_final(event)
```

### 12.5 典型交互时序

```
PC Agent                          EAI_BOX 语音服务
    │                                    │
    │  ──── WS /v1/events 连接 ────►     │  (长连接建立)
    │                                    │
    │                                    │  ← 用户说"小具同学"
    │  ◄──── wakeup.detected ────        │
    │                                    │
    │  ──── POST /v1/tts ────►           │  "我已就绪，请下达指令"
    │  ◄──── tts.started ────            │
    │  ◄──── tts.finished ────           │
    │                                    │
    │  ──── POST /v1/asr ────►           │  (开始录音)
    │                                    │  ← 用户说"启动场景识别"
    │  ◄──── asr.final ────              │  text="启动场景识别"
    │  ◄──── HTTP 200 响应 ────          │
    │                                    │
    │  ... PC 执行任务 ...               │
    │                                    │
    │  ──── POST /v1/tts ────►           │  "场景识别完成。..."
    │  ◄──── tts.finished ────           │
    │                                    │
```

### 12.6 故障排查

| 现象 | 原因 | 解决 |
|------|------|------|
| `/health` 连接超时 | 服务未启动或 IP 错误 | 检查服务进程、ping ARM |
| `/health` 返回 `ready: false` | 模型加载失败 | 检查模型文件路径 |
| ASR 始终超时 | 麦克风不可用 | 检查音频设备、`sounddevice` |
| TTS 无声音 | 播放器不可用 | 检查 `aplay`/`ffplay` 是否安装 |
| WS 连接被拒 | 防火墙 | `ufw allow 8765` |
| 唤醒词不响应 | 模型不匹配 | 确认 `.table` 文件对应正确唤醒词 |
| PC curl 被代理劫持 | 系统代理 | 加 `--noproxy '*'` 或设 `NO_PROXY` |

---

## 附录：错误码表

| 错误码 | 含义 | 是否可重试 |
|--------|------|-----------|
| `OK` | 成功 | 否 |
| `WAKEUP_TIMEOUT` | 唤醒超时 | 是 |
| `ASR_TIMEOUT` | 未采集到有效语音 | 是 |
| `ASR_ENGINE_UNAVAILABLE` | ASR 模型或依赖不可用 | 否 |
| `AUDIO_DEVICE_UNAVAILABLE` | 麦克风或声卡不可用 | 否 |
| `TTS_EMPTY_TEXT` | 播报文本为空 | 否 |
| `TTS_CANCELLED` | 播报被取消 | 视取消来源 |
| `TTS_ENGINE_UNAVAILABLE` | TTS 模型或依赖不可用 | 否 |
| `SPEECH_SERVICE_UNAVAILABLE` | ARM 服务不可达 | 是 |
| `SPEECH_SERVICE_BAD_RESPONSE` | ARM 返回非 JSON | 否 |
