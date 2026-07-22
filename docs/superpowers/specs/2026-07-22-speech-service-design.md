# Speech Service Design: PC Inference + EAI_BOX Audio Bridge

> **日期**：2026-07-22  
> **状态**：已确认  
> **范围**：`src/embodied_agent/speech/`、`deploy/linux/`

---

## 1. 目标

- EAI_BOX（Linux 设备，192.168.0.199）只负责音频采集和播放，**不安装任何推理库**。
- PC（Windows 开发/调试环境）运行所有 AI 推理：唤醒词、VAD、ASR、TTS。
- PC 端使用 `aubo_dev` 官方模型文件（ASR/TTS）和现有 Azure `.table` 唤醒词模型（临时方案）。
- 推理默认走 GPU（`onnxruntime-gpu` + CUDA provider）。
- 唤醒词引擎预留可替换接口，后续可通过配置切换，无需大改代码。
- 模型文件不进入 Git。

---

## 2. 架构

```
┌─────────────────────────────────────────────────────────────┐
│                        Windows PC                            │
│  ┌───────────────────────────────────────────────────────┐  │
│  │              embodied-agent speech pc                  │  │
│  │  ┌─────────────┐  ┌───────────┐  ┌─────────────────┐  │  │
│  │  │ Azure/table │  │ SileroVAD │  │ Qwen3-ASR       │  │  │
│  │  │ wake word   │──│  VAD      │──│  (sherpa-onnx)  │  │  │
│  │  │ (temporary) │  │           │  │                 │  │  │
│  │  └─────────────┘  └─────┬─────┘  └─────────────────┘  │  │
│  │                         │                              │  │
│  │  ┌──────────────────────┴──────────────────────────┐   │  │
│  │  │              RealtimeSession (VAD + buffer)       │   │  │
│  │  └───────────────────────────────────────────────────┘   │  │
│  │                         │                                │  │
│  │  ┌──────────────────────┴──────────────────────────┐    │  │
│  │  │              Piper TTS (GPU/ONNX)                 │    │  │
│  │  └───────────────────────────────────────────────────┘    │  │
│  └───────────────────────────────────────────────────────────┘  │
│                              ▲                                  │
│           WS /v1/audio       │      HTTP/WS /v1/*               │
│         (int16 PCM + JSON)   │      (Agent API)                 │
│                              ▼                                  │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │                      PC Agent / debug client                │  │
│  └───────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
                              ▲
                              │ WS /v1/audio
                              │ (int16 PCM + JSON)
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                    Linux (192.168.0.199)                     │
│  ┌───────────────────────────────────────────────────────┐  │
│  │          embodied-agent speech eai-bridge              │  │
│  │   sounddevice (capture)  ──►  websockets  ──►  aplay    │  │
│  └───────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. 组件

| 组件 | 位置 | 职责 |
|------|------|------|
| `SpeechConfig` | `config.py` | 环境变量配置，默认指向 `aubo_dev/` 官方模型 |
| `AzureKeywordWakeWord` | `engines/azure_wakeup.py` | 临时唤醒引擎，读 `.table` 模型 |
| `WakeWordEngine` (abstract) | `engines/base.py` | 统一唤醒接口：`process(pcm) -> int` |
| `Qwen3ASR` | `engines/qwen3_asr.py` | sherpa-onnx Qwen3-ASR |
| `PiperTTS` | `engines/piper_tts.py` | Piper ONNX TTS |
| `SileroVAD` + `RealtimeSession` | `vad.py` / `session.py` | VAD + 语音段缓存 |
| `EaiAudioBridge` | `eai_bridge.py` | Linux 端音频桥（录音/播放） |
| `CaptureAudioIO` | `audio_io.py` | sounddevice 录音封装 |
| `AplayPlayer` | `eai_bridge.py` | 调用 `aplay` 播放 WAV |
| `SpeechPipeline` | `pc_service.py` | PC 端推理编排 |
| FastAPI app | `pc_service.py` | Agent HTTP/WS API |

---

## 4. 数据流

1. **EAI_BOX 录音**：`CaptureAudioIO` 以 16 kHz、mono、int16 采集，每 chunk 100 ms（1600 samples），通过 WS `/v1/audio` 发给 PC。
2. **PC 唤醒检测**：`SpeechPipeline.on_bridge_pcm()` 还原 `np.int16`，喂给唤醒引擎。检测到后发布 `wakeup.detected`，关闭唤醒监听，重置 VAD session。
3. **PC VAD + ASR**：唤醒后的 chunk 进入 `RealtimeSession.push_chunk()`，检测语音起止。`speech_end` 时把音频交给 `Qwen3ASR.decode()`，结果通过 `/v1/events` 发布 `asr.final`。
4. **PC TTS + 回播**：Agent 调用 `POST /v1/tts`，`PiperTTS` 合成音频，PC 通过 WS 发送 `playback_start` + PCM 字节 + `playback_end`，EAI_BOX 用 `aplay` 播放。
5. **打断**：TTS 播放期间检测到唤醒词，或 Agent 调用 `POST /v1/tts/cancel`，PC 发 `cancel_playback`，EAI_BOX 停止 `aplay`。

---

## 5. 配置

环境变量前缀：`AUBO_SPEECH_`

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `AUBO_SPEECH_KEYWORD_MODEL_PATH` | `aubo_dev/aubo_app/adapters/speech/resources/wakeup_xiaoyitx.table` | Azure 唤醒词模型 |
| `AUBO_SPEECH_VAD_MODEL_PATH` | `aubo_dev/aubo_app/adapters/speech/resources/silero_vad.onnx` | VAD 模型 |
| `AUBO_SPEECH_ASR_MODEL_DIR` | `aubo_dev/MODELS/asr` | ASR 模型目录 |
| `AUBO_SPEECH_TTS_MODEL_PATH` | `aubo_dev/MODELS/tts/zh/zh_CN-huayan-medium.onnx` | TTS 模型 |
| `AUBO_SPEECH_ASR_PROVIDER` | `cuda` | ASR 推理设备 |
| `AUBO_SPEECH_WAKEUP_ENGINE` | `azure` | 唤醒引擎类型 |
| `AUBO_SPEECH_PC_HOST` | `0.0.0.0` | PC 服务绑定地址 |
| `AUBO_SPEECH_PC_PORT` | `9000` | PC WebSocket 端口 |
| `AUBO_SPEECH_PC_HTTP_PORT` | `8765` | PC HTTP 端口 |
| `AUBO_SPEECH_EAI_BOX_HOST` | `192.168.1.153` | bridge 连接目标 IP |

---

## 6. 依赖分组

`pyproject.toml` 中保留三个 extras：

- `speech-bridge`：仅 `sounddevice`、`websockets`、`numpy`、`loguru`。Linux 端只装这个。
- `speech-pc`：完整推理依赖，包括 `onnxruntime-gpu`、`sherpa-onnx`、`piper-tts`、`azure-cognitiveservices-speech`、`pvporcupine`、`fastapi`、`uvicorn` 等。
- `speech`：`speech-bridge` + `speech-pc`，开发全量安装。

---

## 7. 错误处理

- **模型缺失**：初始化时检查文件存在性；`/health` 返回 `ready: false` 并列出缺失项。
- **Linux bridge 断连**：自动重连（指数退避），不会退出。
- **TTS 失败**：返回 `ok: false` + `TTS_ENGINE_UNAVAILABLE`。
- **ASR 无有效语音**：发布 `asr.failed` 事件。
- **唤醒词替换**：通过 `AUBO_SPEECH_WAKEUP_ENGINE` 切换，缺失依赖时给出明确错误。

---

## 8. 测试

- **单元测试**：协议序列化、mock 唤醒引擎、`RealtimeSession` 状态、`AplayPlayer` 调用、`SpeechConfig` 解析。
- **集成测试**：PC `/health`、`Qwen3ASR` 识别 WAV、`PiperTTS` 合成、EAI_BOX bridge 与 PC 端到端联调。
- **部署验证**：Linux 远程只装 `speech-bridge`，确认无 `onnxruntime`、`sherpa-onnx`、`piper-tts`。

---

## 9. 部署

- **Linux EAI_BOX**：使用 `deploy/linux/setup.sh bridge`，只安装 bridge 依赖；启动脚本保持服务运行直到手动停止。
- **远程下载走本机网络**：如果远程 Linux（192.168.0.199）无法直接访问 PyPI，`setup.sh` 支持通过本地 PC 作为 HTTP/HTTPS 代理下载依赖（通过 `PROXY` 环境变量传入 PC 地址），或预先把 wheel 包拷贝到远程后离线安装。
- **Windows PC**：本地用 uv/venv 安装 `.[speech-pc]`，并确保 `onnxruntime-gpu` 优先于 CPU 版本。
- 模型文件通过 `.gitignore` 排除，部署时单独拷贝到 `aubo_dev/`。

---

## 10. 风险

| 风险 | 应对 |
|------|------|
| `onnxruntime-gpu` 被 CPU 版覆盖 | setup.sh / install 后卸载 `onnxruntime` 再装 `onnxruntime-gpu` |
| Azure `.table` 唤醒效果不佳 | 接口已预留，可切换 Porcupine 或重新训练模型 |
| Linux bridge 安装到推理库 | extras 严格分离，部署脚本只装 `speech-bridge` |
| PC GPU 环境不一致 | 配置 `AUBO_SPEECH_ASR_PROVIDER` 可回退到 cpu |
