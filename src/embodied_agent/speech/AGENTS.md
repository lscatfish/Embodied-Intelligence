# speech/ — 语音模块

一句话定位：语音全链路（唤醒词/VAD/ASR/TTS 推理）全部在 PC 端完成；EAI_BOX 只做麦克风音频采集上传与 PC 音频播放（aplay），两端经 WebSocket 桥接。

## 文件地图

- `client.py` — SpeechClient：Agent 端客户端，连 PC 服务的 WS 事件流（/v1/events）+ HTTP TTS（/v1/tts），断线指数退避自动重连
- `pc_service.py` — PC 语音服务（FastAPI）：唤醒/VAD/ASR/TTS 编排 + 对 Agent 的 HTTP/WS API + 统一 JSONL 日志 sink
- `eai_bridge.py` — EAI_BOX 桥接入口：麦克风采集 → WS 发 PC；PC 音频 → 本地 aplay 播放；日志经 WS 推到 PC ingest 端口
- `bridge.py` — BridgeConnection（PC 侧）：WS 生命周期 + PCM 16KB 分片发送（5s 超时 × 3 次重发）+ 播放 seq 追踪
- `protocol.py` — WS/HTTP 消息模型（pydantic）：BridgeHello / PlaybackControl / AgentEvent / Asr·Tts 请求响应
- `config.py` — SpeechConfig：环境变量配置，前缀 `AUBO_SPEECH_`；模型根目录 `speech_models/`
- `audio_io.py` — sounddevice 采集/播放封装（AudioIO / CaptureAudioIO）
- `session.py` — RealtimeSession：PCM 流经 VAD 切分为语音段
- `vad.py` — SileroVAD 封装（ONNX Runtime）
- `engines/base.py` — WakeWordEngine 抽象 + 工厂 `create_wake_word_engine()`（"azure" / "oww"）
- `engines/oww_wakeup.py` — openWakeWord 唤醒引擎（embedding + sklearn 分类器，纯 CPU）
- `engines/azure_wakeup.py` — Azure 关键词唤醒引擎（临时方案）
- `engines/qwen3_asr.py` — Qwen3-ASR 识别引擎（sherpa-onnx）
- `engines/piper_tts.py` — Piper 离线 TTS 引擎

## 关键约定

- **改桥接代码必须同步部署包**：盒子实际跑的是 `deploy/linux/bridge_dist/`（自包含包），不是本目录。改 `eai_bridge.py` / `audio_io.py` / `config.py` / `protocol.py` 任一个，必须同步修改 `deploy/linux/bridge_dist/` 下的同名文件（bridge_dist 是铺平拷贝，import 从 `embodied_agent.speech.xxx` 改为裸 `xxx`），并在 `docs/devlog/` 记一笔。
- **同步后部署**：用 `python deploy/linux/remote_deploy.py <user>@<box-ip> deploy` 一键重推（或手动 `scp -r deploy/linux/bridge_dist`），详见 `deploy/linux/README.md`；盒子无外网，`setup.sh` 自动走 PC 18080 代理装依赖。
- **端口约定**（`AUBO_SPEECH_` 前缀，bridge_dist/.env 由 PC 编辑后随部署下发）：PC WS 9000 / HTTP 8765 / 日志 ingest 8081；`BRIDGE_TARGET_HOST` 为 PC IP，部署时自动 patch。

## 注意事项

- 桥接发送黑洞教训（bridge.py 头注）：Wi-Fi 丢包会让单个大帧 send 阻塞数十秒——PCM 必须走 BridgeConnection 的分片+超时+重发，不要裸 `ws.send` 大帧。
- 播放回执按 seq 精确匹配（playback_start 下发、playback_done 回显），防连续播报串话；TTS 侧另按 request_id 匹配 tts.finished。
- 推理引擎（onnxruntime/sherpa-onnx/piper 等）均为可选依赖，import 失败延迟到使用时抛错；bridge_dist 不含任何推理库，不要把项目依赖塞进它的 requirements.txt。
