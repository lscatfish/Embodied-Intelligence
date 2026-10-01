# EAI_BOX 盒子端推理语音服务包（speech_dist）

自包含部署包：**唤醒/VAD/ASR/TTS 全部在 AI 盒子（aarch64 CPU）上运行**，音频采集/播放走本地设备，
对外暴露与 PC 语音服务相同的接口（`/health`、`/v1/asr`、`/v1/tts`、`/v1/tts/cancel`、`/v1/events`），
PC 端 `SpeechClient` 只需把地址指向盒子 IP:9765。

与 `bridge_dist`（PC 端推理的音频桥）并列、独立 `.env`、独立部署流程。推理位置（PC 端推理/盒子端推理）
由前端切换，部署入口按当前推理位置选择目标包。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `box_service.py` | 入口：uvicorn 启动 FastAPI 语音服务 |
| `pc_service.py` | 语音服务应用：管线 + HTTP/WS API（铺平拷贝自 `src/embodied_agent/speech/pc_service.py`，音频本地化） |
| `playback.py` | 本地播放（aplay）与播放回执追踪（对应 PC 侧 BridgeConnection 接口） |
| `log_push.py` | 日志 WS 推 PC 日志采集端口（source=speech，队列+独立 sender，不阻塞） |
| `audio_io.py` | sounddevice 采集（拷贝自 bridge_dist） |
| `engines/` | 唤醒（azure/kws）、ASR（Qwen3-ASR int8）、TTS（Piper）引擎（铺平拷贝） |
| `session.py` / `vad.py` / `config.py` / `protocol.py` | 会话/VAD/配置/协议（铺平拷贝） |
| `requirements.txt` | aarch64 CPU 依赖（onnxruntime CPU、 sherpa-onnx 等；已移除 OWW 时代的 scikit-learn/scipy） |
| `setup.sh` | 创建 venv + 经 PC 18080 代理装依赖（自动探测 PC IP） |
| `.env` | 盒子端配置（PC 编辑后随部署下发；`AUBO_SPEECH_BRIDGE_TARGET_HOST` 部署时自动 patch 为 PC IP） |
| `start.sh` / `stop.sh` | 前台调试用启动/停止 |

## 同步纪律（强制）

本包是 `src/embodied_agent/speech/` 的铺平拷贝。改动 `src` 中以下文件必须同步本包同名文件
（反之亦然）：`pc_service.py`、`config.py`、`protocol.py`、`session.py`、`vad.py`、
`audio_io.py`、`engines/*.py`。同步时把绝对 import（`embodied_agent.speech.*`）改为裸 import。
未同步会导致 PC 端与盒子端推理行为漂移。详见 `src/embodied_agent/speech/AGENTS.md`。

## 模型布局（部署时随包传输）

模型不放在本包内，独立存放于 `~/MyProj/speech_models/`（重部署代码不清模型）：

```
~/MyProj/speech_models/
├── asr/                    # Qwen3-ASR（conv_frontend/encoder.int8/decoder.int8/tokenizer）
├── speech_resources/       # silero_vad.onnx + wakeup_xiaoyitx.table
├── tts/zh/                 # zh_CN-huayan-medium.onnx(.json)
├── kws/                    # sherpa-onnx KWS 模型 + keywords_xiaoju.txt
└── speech/                 # wakeup_reply.wav 等预合成音频
```

## 环境变量

前缀 `AUBO_SPEECH_`，默认值见 `config.py`；关键项：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AUBO_SPEECH_PC_HTTP_PORT` | `9765` | 服务端口（HTTP/WS 同端口） |
| `AUBO_SPEECH_BRIDGE_TARGET_HOST` | `192.168.0.100` | PC IP（日志推送目标，部署时自动 patch） |
| `AUBO_SPEECH_LOG_INGEST_PORT` | `8081` | PC 日志采集端口 |
| `AUBO_SPEECH_WAKEUP_ENGINE` | `azure` | 唤醒引擎（azure / kws，与前端同步） |
| `AUBO_SPEECH_ASR_PROVIDER` | `cpu` | 推理 provider（只支持 CPU） |
| `AUBO_SPEECH_ASR_NUM_THREADS` | `4` | ASR 解码线程数 |
| `AUBO_SPEECH_ASR_IDLE_UNLOAD_S` | `0` | 解码后卸载 ASR 释放内存（>0 启用） |
| `AUBO_SPEECH_ASSETS_DIR` | `~/MyProj/speech_models/speech` | Agent 固定 WAV 的盒端素材目录；PC 传入路径只用于提取文件名 |
| `AUBO_SPEECH_DEBUG_DUMP_DIR` | （空） | 默认关闭；设置为目录后，每个喂给 ASR 的 VAD 段会转储为 `asr_dump_<时间戳>.wav`，用于 issue #237 取证 |

模型路径默认指向 `~/MyProj/speech_models`，如需覆盖在 `.env` 显式配置
（`AUBO_SPEECH_KEYWORD_MODEL_PATH`、`AUBO_SPEECH_VAD_MODEL_PATH`、`AUBO_SPEECH_ASR_MODEL_DIR`、
`AUBO_SPEECH_TTS_MODEL_PATH`、`AUBO_SPEECH_KWS_MODEL_DIR`、`AUBO_SPEECH_KWS_KEYWORDS_FILE`、`AUBO_SPEECH_KWS_THRESHOLD`、
`AUBO_SPEECH_ASSETS_DIR`、`AUBO_SPEECH_WAKEUP_REPLY_PATH`）。

## 部署与运维

推荐通过前端部署按钮（按推理位置自动选择本包）或命令行脚本：

```powershell
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> deploy --package speech
```

systemd 用户服务名 `eai-speech.service`；断 SSH 存活依赖 `loginctl enable-linger`（部署器自动处理）。

systemd 单元模板唯一来源为部署器内置 `UNIT_TEMPLATE`（`src/embodied_agent/gui/ops/speech/box_deploy.py`），CLI 与 GUI 共用；本包内不再保留 `ai-box-speech.service` 死文件。

## 注意事项

- 只考虑 CPU 推理：`AUBO_SPEECH_ASR_PROVIDER` 固定为 `cpu`；ASR 为 Qwen3-ASR int8，不降级。
- Azure 唤醒引擎依赖 `azure-cognitiveservices-speech`（aarch64 需系统库），装不上时请切换 KWS
  （纯 ONNX + sherpa-onnx，跨平台）；引擎 import 失败延迟到使用时抛错，服务仍可启动。
- 播放依赖 ALSA `aplay`，无声卡/权限问题时先手动 `aplay some.wav` 验证。
- **麦克风增益**：ALC256 模拟输入若被调成 Mic Boost +30dB / Capture +30dB（合计 +60dB），
  麦克风会满幅削顶（静音 RMS≈0.7），Silero VAD 永远等不到 800ms 静音 → 分段膨胀到
  数十秒 → ASR 解码出垃圾。遇到"唤醒后指令识别不了 / 识别成环境音"先跑
  `bash fix_mic_gain.sh` 归一增益，持久化 `sudo alsactl store`（2026-09-18 现场故障）。
- 日志经 WS 推 PC 日志采集端口，source=speech；推送断线自动重连、队列满丢弃，不阻塞主循环；
  本地 stderr/journald 仍保留兜底。
- `venv/`、`data/`、`logs/`、`*.pid` 均为本地生成，不要提交 Git；`.env` 由 PC 编辑并随部署同步。
- **speech 与 bridge 两语音服务互斥**（issue #237）：`eai-speech.service` 与 `eai-bridge.service`
  同时运行会抢同一麦克风/喇叭。unit 模板已声明 `Conflicts=eai-bridge.service`，部署/启动 speech 服务
  前会自动停用对端 bridge 服务；对端未安装/未运行不阻塞。互斥修复生效前需重新部署 speech 包或
  在部署面板手动停止 bridge。
