# Embodied-Intelligence

Embodied Intelligence for Innovation Competition

## 语音服务

语音子系统已重构为 **EAI_BOX 只负责音频采集和播放，所有 AI 推理都在 PC 上运行** 的架构。

### 依赖分组

语音相关依赖已拆分为两个可选组，方便分别部署：

| 部署目标 | 安装方式 | 包含的依赖 |
| --- | --- | --- |
| EAI_BOX 桥接端 | `pip install .[speech-bridge]` | `sounddevice`、`websockets`（仅音频 I/O 和网络） |
| PC 推理端 | `pip install .[speech-pc]` | `fastapi`、`uvicorn`、`pvporcupine`、`onnxruntime`、`sherpa-onnx`、`piper-tts` 等完整推理引擎 |
| 开发 / 单机全功能 | `pip install .[speech]` | 同时安装桥接端和 PC 端依赖 |

使用 uv 时：

```bash
# EAI_BOX 桥接端
uv sync --extra speech-bridge

# PC 推理端
uv sync --extra speech-pc

# 开发环境（含测试和完整语音功能）
uv sync --extra speech --extra dev
```

### PC 端（推理端）

```bash
embodied-agent speech pc
```

环境变量：

- `AUBO_SPEECH_PC_HOST` — 绑定地址（默认 `0.0.0.0`）
- `AUBO_SPEECH_PC_PORT` — EAI_BOX 桥接 WebSocket 端口（默认 `9000`）
- `AUBO_SPEECH_PC_HTTP_PORT` — Agent HTTP/WebSocket 端口（默认 `8765`）
- `AUBO_SPEECH_PORCUPINE_KEYWORD_PATH` — `.ppn` 唤醒词模型路径
- `AUBO_SPEECH_PORCUPINE_ACCESS_KEY` — Picovoice AccessKey（部分模型需要）
- `AUBO_SPEECH_PORCUPINE_SENSITIVITY` — 唤醒词灵敏度（默认 `0.5`）
- `AUBO_SPEECH_VAD_MODEL_PATH` — `silero_vad.onnx` 路径
- `AUBO_SPEECH_ASR_MODEL_DIR` — Qwen3-ASR 模型目录
- `AUBO_SPEECH_TTS_MODEL_PATH` — Piper TTS `.onnx` 模型路径

### EAI_BOX 端（音频 I/O）

```bash
embodied-agent speech eai-bridge
```

把 `AUBO_SPEECH_PC_HOST` 设置为 PC 的 IP 地址。

### Agent 接口

PC 端语音服务对外暴露的接口与旧的 ARM 语音服务保持一致：

- `GET /health`
- `POST /v1/asr`
- `POST /v1/tts`
- `POST /v1/tts/cancel`
- `WS /v1/events`

### 运行测试

```bash
uv sync --extra speech --extra dev
uv run pytest tests/speech -v
```

需要真实模型文件的集成测试会在模型不存在时自动跳过。

