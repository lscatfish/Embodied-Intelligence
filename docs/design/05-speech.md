# 语音模块详细设计

## 概述

语音模块采用 **asyncio 原生事件循环 + 服务对象/任务对象** 架构。推理位置双模式（ADR 0008）：**PC 端推理**（语音全链路在 PC 完成，EAI_BOX 只做音频采集/播放）与**盒子端推理**（语音全链路在 AI 盒子 CPU 上运行，PC 仅作为客户端）。总决赛按赛题规则使用现场盒子端推理：

- **PC 语音服务**（`src/embodied_agent/speech/pc/pc_service.py`）：PC 端推理的语音核心，常驻 FastAPI 服务，负责唤醒词检测、VAD 语音活动检测、ASR 语音识别、TTS 语音合成，并通过 WebSocket 与 EAI_BOX 盒子和 Agent 端双向通信。
- **EAI_BOX 音频桥**（`src/embodied_agent/speech/eai_bridge.py`）：PC 端推理时运行在盒子上，负责采集麦克风音频上传 PC、接收 PC 下发的 PCM 并调用 `aplay` 播放。
- **盒子端推理服务**（`deploy/linux/speech_dist/`）：盒子端推理时运行在 AI 盒子（aarch64 CPU）上，唤醒/VAD/ASR/TTS 全部本地完成，对外暴露与 PC 端一致的接口，见[盒子端推理（speech_dist）](#盒子端推理speech_dist)。
- **Agent 端 SpeechClient**（`src/embodied_agent/speech/client/client.py`）：连接语音服务的事件流与 TTS HTTP 接口，断线自动重连；播报入口统一收口到 `client/announcer.py` 的 `Announcer`。
- **GUI 语音服务管理**（`src/embodied_agent/gui/ops/speech/service.py`）：负责在本地 spawn/停止 PC 语音服务；推理位置切换事务在 `gui/ops/speech/location.py`，唤醒引擎切换在 `gui/ops/speech/env.py`。

当前实现已把多次偶发卡死事故定位到终局根因（见[事故根因与演进](#事故根因与演进)），并据此重构了 Azure 唤醒引擎喂流、PCM 发送超时重传、事件循环看门狗、GUI 子进程日志重定向等机制。

## 组件架构

### PC 端推理（当前模式，音频桥在盒子）

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              PC（Windows）                                    │
│  ┌───────────────────────────────────────────────────────────────────────┐  │
│  │                    SpeechPipeline（asyncio 事件循环）                   │  │
│  │  ┌──────────────┐  ┌─────────────┐  ┌───────────┐  ┌───────────────┐  │  │
│  │  │  唤醒引擎      │  │ Silero VAD  │  │ Qwen3 ASR │  │  Piper TTS    │  │  │
│  │  │Azure(默认)/KWS│  │(RealtimeSession)│ │(sherpa-onnx)│ │(CPU, 61MB) │  │  │
│  │  │  (feeder 线程)│  └──────┬──────┘  └─────┬─────┘  └───────┬───────┘  │  │
│  │  └──────┬───────┘         │               │                │         │  │
│  │         ▼                 ▼               ▼                ▼         │  │
│  │  on_bridge_pcm ──▶ session.push_chunk ──▶ asr.decode ──▶ tts.synthesize │  │
│  │         │                                                 │         │  │
│  │         │            AgentEvent(ws)                       │         │  │
│  │         │    wakeup.detected / asr.final / tts.finished   │         │  │
│  │         │◀────────────────────────────────────────────────│         │  │
│  │         │                                                 │         │  │
│  │         └──────────────▶ send_pcm_to_bridge ──────────────┘         │  │
│  │                                                           │         │  │
│  │                              ┌──────────────────┐        │         │  │
│  │                              │ _loop_watchdog   │        │         │  │
│  │                              │ (5s hb + 栈转储) │◀───────┘         │  │
│  │                              └──────────────────┘                  │  │
│  └───────────────────────────────────────────────────────────────────────┘  │
│          ▲                                            ▲                      │
│          │ WebSocket /v1/audio                        │ WebSocket /v1/events │
│          │                                            │ HTTP /v1/tts         │
│  ┌───────┴────────┐                          ┌────────┴─────────┐           │
│  │   EAI_BOX      │                          │ Agent SpeechClient│           │
│  │ (eai_bridge.py)│                          │ (client/client.py)│           │
│  │ mic ──▶ aplay  │                          │ speak / wait      │           │
│  └────────────────┘                          └───────────────────┘           │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 盒子端推理（总决赛使用，全链路在盒子 CPU）

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              AI 盒子（aarch64 CPU）                            │
│  ┌───────────────────────────────────────────────────────────────────────┐  │
│  │   SpeechPipeline（speech_dist 铺平拷贝，音频本地采集/播放）             │  │
│  │   ┌──────────────┐  ┌─────────────┐  ┌───────────┐  ┌─────────────┐   │  │
│  │   │  唤醒引擎      │  │ Silero VAD  │  │ Qwen3 ASR │  │  Piper TTS  │   │  │
│  │   │Azure(默认)/KWS│  │(RealtimeSession)│ │(sherpa-onnx)│ │(CPU, 61MB)│   │  │
│  │   └──────┬───────┘  └──────┬──────┘  └─────┬─────┘  └──────┬──────┘   │  │
│  │          └─────▶ session.push_chunk ──▶ asr.decode ──▶ tts.synthesize  │  │
│  │                                │                          │           │  │
│  │              capture ──────────┘（sounddevice 本地采）       │           │  │
│  │                                        playback.py ──▶ aplay 本地播放  │  │
│  └───────────────────────────────────────────────────────────────────────┘  │
│         ▲   HTTP/WS 同端口 9765（/health /v1/asr /v1/tts /v1/events）       │
│         │   日志 WS 推 PC ingest 8081（source=speech）                      │
│  ┌──────┴────────┐                                                          │
│  │     PC        │                                                          │
│  │ SpeechClient  │── 推理位置 box → speech_url = http://<box-ip>:9765       │
│  │ (client.py)   │    GUI 部署 speech_dist + systemd eai-speech.service     │
│  └───────────────┘                                                          │
└─────────────────────────────────────────────────────────────────────────────┘
```

两个模式的组件与接口细节：唤醒/VAD/ASR/TTS 同一套管线代码，差异仅在传输层——PC 端推理音频经 WS
桥接（`pc/bridge.py` + `eai_bridge.py`），盒子端推理音频走盒子本地 sounddevice 采集与
`playback.py` 播放（无 `/v1/audio`，`box_service.py` 入口，见[盒子端推理（speech_dist）](#盒子端推理speech_dist)）。

## PC 语音服务：SpeechPipeline

`SpeechPipeline` 是 PC 端语音核心（`src/embodied_agent/speech/pc/pc_service.py`），由 `create_app()` 在 FastAPI 生命周期中实例化，并在关闭时销毁。对外接口：`/health`、`/v1/asr`、`/v1/tts`、`/v1/tts/cancel`、WS `/v1/events`、WS `/v1/audio`（HTTP 与 WS 同一 uvicorn 单端口 9765 承载）。

### 音频入口：`on_bridge_pcm`

每个音频块来自 EAI_BOX 的 `/v1/audio` WebSocket，格式为 16 kHz、单声道、int16 PCM。处理链：

1. **唤醒词检测**：仅在 `_wakeup_enabled=True` 时执行。调用 `self.wake.process(pcm)`，命中后发布 `wakeup.detected`、禁用唤醒、重置 VAD session，并异步播放预合成唤醒应答。
2. **VAD / 流式 ASR 缓存**：唤醒后，音频进入 `RealtimeSession.push_chunk()`。
   - `speech_start`：用户开始说话。
   - `speech_end`：检测到足够静音，取出缓存音频送 ASR 解码；解码后**先执行 `unload_asr()` 再发布 `asr.final`**；最后重新启用唤醒监听。
   - `interrupt`：当前正在播报时被用户插话，调用 `cancel_tts("wakeup")`。

### 唤醒应答播放抑制

唤醒命中后播放预合成 WAV 期间，会设置 `_vad_suppress_until = 当前时间 + 音频时长 + 0.4s`，避免麦克风把机器人自己的应答采成用户指令。

### ASR 显存释放策略

Qwen3-ASR 默认使用 CUDA 推理，模型约 942 MB。ONNX Runtime 的 CUDA arena 在 session 存活期间不会把显存还给驱动，因此提供 `asr.unload()` 显式析构。

当前策略（保险方案）：

- 配置项 `AUBO_SPEECH_ASR_IDLE_UNLOAD_S`：语义为开关，`>0` 启用，`=0` 禁用（显存常驻）。**默认 `0.0`**。
- 启用时，ASR 解码完成后、发布 `asr.final` 之前，先把 recognizer 置 `None` 并 `gc.collect()`，再通知 Agent。
  - 此时 Agent 尚未收到文本、LLM 尚未开始生成，GPU 大概率空闲，`cudaFree` 可瞬时完成；
  - 即使撞上 GPU 忙，阻塞也仅表现为本次识别变慢，不会连累后续 TTS/播报环节。

### TTS 串行化与播报保障

TTS 调用路径：

```
Agent POST /v1/tts
  └─▶ do_agent_tts(req)  [_tts_lock 串行]
        ├─▶ 发布 tts.started
        ├─▶ 合成 PCM（Piper，CPU，约 61 MB）
        ├─▶ 有 bridge 时 send_pcm_to_bridge(pcm, sr, seq)
        │     └─▶ 等 playback_done 回执（按 seq 匹配）
        └─▶ 发布 tts.finished（成功/失败都发）
```

关键保护：

- `_tts_lock`：防止连续/并发 TTS 的 PCM 流交叉、回执串话。
- `_bridge_send_lock`：取消控制帧与 PCM 帧不会并发发送。
- `send_pcm_to_bridge`（`pc/bridge.py::BridgeConnection`）：
  - PCM 按 **16 KB 分片**发送（`PCM_CHUNK_BYTES = 16 * 1024`）；
  - 单次 `send` 设置 **5 秒超时**（`SEND_TIMEOUT_S = 5.0`），避免 Wi-Fi 丢包时 TCP 重传退避导致无限阻塞；
  - 整段最多重发 **3 次**（`SEND_MAX_ATTEMPTS = 3`），盒子收到重复 `playback_start` 会重置缓冲，天然幂等；
  - 3 次都失败则主动关闭 bridge WebSocket，触发盒子重连，并由 `do_agent_tts` 兜底发布 `tts.finished`，防止 Agent 白等。
- `_wait_playback_done(seq, timeout)`：按 `seq` 精确匹配 bridge 的 `playback_done` 回执；旧版 bridge 无 `seq` 时走超时兜底。

### 循环看门狗：`_loop_watchdog`

```python
async def _loop_watchdog(dump_dir: Path, interval_s: float = 5.0, dump_threshold_s: float = 15.0)
```

- 每 5 秒记录 `pc hb alive`；若循环 lag > 1 秒记 warning，> 15 秒记 error。
- 每个心跳周期重新布防 `faulthandler.dump_traceback_later(15s, file=dump_file)`；事件循环一旦冻结超过 15 秒，C 级定时器在冻结进行中把全线程 Python 栈 dump 到 `data/logs/loop_dump_YYYYmmdd_HHMMSS.txt`。

## 唤醒引擎：Azure Keyword（默认）/ sherpa-onnx KWS

`src/embodied_agent/speech/engines/base.py::create_wake_word_engine()` 按 `SpeechConfig.wakeup_engine`（默认 `azure`）工厂创建，GUI「语音服务」面板可切换（`GET/POST /api/speech/env`，切 kws 需模型就绪，见 `gui/ops/speech/env.py`）。

### Azure Keyword（`engines/azure_wakeup.py`）

Azure Speech SDK 的 `PushAudioInputStream.write()` 在识别会话结束（唤醒命中/取消）时，偶发阻塞 87~116 秒等待 SDK 重建会话恢复消费，期间会拖死整个音频管道。

重构后采用**喂流队列 + 专职 feeder 线程**隔离：

- `process(pcm)` 不再直接写流，而是把 PCM 字节投入有界队列 `_feed_queue`（`maxsize=_FEED_QUEUE_MAX = 20`，约 2 秒音频）。
- 队列满时**丢弃最旧**的块（唤醒场景陈旧音频无价值）。
- 专职 `azure-wake-feeder` 后台线程执行 `stream.write()`；write 阻塞只影响本线程，不阻塞主事件循环。
- 唤醒命中后通过 `_arm_async()` 在后台线程重新武装 `recognize_once_async`，并记录 re-arm cost。

效果：SDK 慢重建期间仅唤醒检测暂时打折（软降级），VAD/ASR/TTS 不受影响。

### sherpa-onnx KWS（`engines/kws_wakeup.py`）

中文关键词检测（WenetSpeech zipformer，拼音建模），纯 CPU 流式推理，无 Azure SDK 会话重建阻塞问题。接口与 `WakeWordEngine` 完全一致。模型/关键词文件就绪口径、精度（fp32/`.int8.onnx`）以本文件常量与 `kws_model_ready()` 为唯一来源（`AUBO_SPEECH_KWS_PRECISION` 切换，默认 fp32）。

## ASR 引擎：Qwen3ASR

`src/embodied_agent/speech/engines/qwen3_asr.py`

- 基于 `sherpa-onnx` 的 Qwen3-ASR，支持 `cpu`/`cuda`/`tensorrt` provider，默认 `cuda`。
- Windows 下预加载 venv 的 `onnxruntime.dll` 与 cuDNN 9 分库，避免系统 `System32` 中的旧版本 DLL 导致 API 版本不匹配崩溃。
- 模型大小：约 942 MB（decoder 721 MB + encoder 174 MB + conv_frontend 42 MB）。
- `unload()`：析构 recognizer + `gc.collect()`，由 PC 服务在解码后按需调用。
- `decode(waveform)`：接受 float32 单声道 16 kHz 波形，返回识别文本。

## TTS 引擎：PiperTTS

`src/embodied_agent/speech/engines/piper_tts.py`

- 离线 CPU 推理，模型约 61 MB。
- 默认 provider 为 CPU，合成实测约 0.18~0.26 秒。
- 支持 `length_scale`/`noise_scale`/`noise_w` 参数调节语速与音色。
- 返回 `(int16 PCM, sample_rate)`。

## EAI_BOX 音频桥：EaiAudioBridge（PC 端推理）

`src/embodied_agent/speech/eai_bridge.py`

PC 端推理模式下盒子端运行的音频桥程序，负责与 PC `/v1/audio` WebSocket 通信。部署源为 `deploy/linux/bridge_dist/`（铺平拷贝，无子包层级）。

- **上行**：`CaptureAudioIO` 采集麦克风，每 100 ms（`bridge_chunk_ms`）一个 int16 块，通过 WS 发到 PC。
- **下行控制帧** `PlaybackControl`：
  - `playback_start`：开始接收一段 PCM，附带 `seq`。
  - `playback_end`：把已接收 PCM 写成临时 WAV，调用 `aplay -D default` 播放。
  - `cancel_playback`：终止当前 `aplay` 进程。
  - `playback_done`：`aplay` 退出后回发给 PC，回显 `seq`。
  - `ping`/`pong`：链路保活。
- **PCM 接收进度取证**：每收到 64 KB 记一次 `playback pcm received: X total`，用于区分"PC 没发"与"盒子没收到"。
- **心跳**：每 5 秒 `hb alive`；心跳停说明盒子事件循环冻结。
- **日志推送**：`_WsLogPushSink` 把盒子 loguru 日志通过 WS 推到 PC `log_ingest_port`（默认 8081），供前端日志查看器统一 tail。

> 盒子端推理时盒子**不**跑本桥，而是跑完整语音服务 `speech_dist`（无 `/v1/audio`，音频本地采集/播放），见[盒子端推理（speech_dist）](#盒子端推理speech_dist)。

## Agent 端：SpeechClient

`src/embodied_agent/speech/client/client.py`（Agent 端消费面 `client/` 子包：`client.py` + `announcer.py` + `health_probe.py`）

Agent 连接语音服务（PC 端推理连 PC、盒子端推理连盒子）的轻量封装：

- **WebSocket 事件流** `/v1/events`：断线后自动重连（指数退避，无限重试）。
- **HTTP TTS** `/v1/tts`：
  - 每次生成唯一 `request_id`；
  - `tts.finished` 事件按 `session_id == request_id` 精确匹配，防止迟到回执解开新等待；
  - 捕获 `httpx.ConnectError` 与 `httpx.TimeoutException` 不抛异常，立即置位 `_tts_event`，让 `wait_for_tts_done` 不白等。
- **事件分发队列**：`_listen` 只入队不执行回调，`_dispatch_loop` 顺序分发。避免业务回调阻塞 WS 读取导致死锁。
- **`apply_config(base_url)`**：热更新语音服务地址；地址变化时断开当前 WS，靠自动重连循环接新地址。

回调接口：

- `on_wakeup(callback)`
- `on_asr_result(callback(text))`
- `on_asr_failed(callback(detail))`
- `on_tts_finished(callback)`
- `on_connection_change(callback(connected))`

等待接口：

- `wait_for_tts_done(timeout=30.0)`

Agent 层播报统一走 `client/announcer.py` 的 `Announcer`（FIFO 串行队列，`announce`/`announce_file` 入队即返、`announce_and_wait` 等播完、`cancel` 清队列+掐在途），业务代码不直接调 `SpeechClient.speak`。

## GUI 本地语音服务管理

`src/embodied_agent/gui/ops/speech/service.py`

`LocalSpeechServiceManager` 负责在 PC 本机启停 `embodied-agent speech pc`。

- **启动**：调用 `spawn_with_file_log(cmd, log_path, cwd)`（`gui/ops/eai_deploy.py` 共享件），把子进程的 `stdout`/`stderr` 重定向到文件，**绝不用 PIPE**。
  - Windows 管道读端无人消费时，loguru 写 `stderr` 会永久阻塞，进而冻结整个子进程事件循环（见事故根因）。
  - 日志文件路径：`data/logs/console_speech_YYYYmmdd_HHMMSS.log`（旧名 `speech_console_*.log` 会撞上 `speech_*` glob，console 原始文本遮蔽 JSONL 语音日志源，issue #124）。
- **停止**：
  1. 先终止本类启动的 `uv run` 启动器进程；
  2. 再按监听端口反查 PID，Windows 用 `netstat -ano` + `taskkill /PID <pid> /T /F` 杀进程树。
  原因：`uv run` 的 python 子进程在启动器被杀后会变成孤儿继续占端口（Windows 无信号转发），必须按端口补杀。
- **状态**：`GET /api/speech/status` 返回 `{ok, running, reachable, ready, url, msg}`；盒子端推理时由 `gui/api/speech.py` 代查盒子 `/health`（`location:"box"`）。
- **端口占用诊断**：`GET /api/speech/port-check`（`ops/speech/port_check.py::SpeechPortChecker`），端口探测/PID 反查复用本类唯一实现。
- **推理位置切换**：`GET/POST /api/speech/inference-location`，事务在 `ops/speech/location.py::InferenceLocationSwitcher`（见[推理位置切换](#推理位置切换)）。
- **唤醒引擎切换**：`GET/POST /api/speech/env`（`ops/speech/env.py` 读写根 `.env` 的 `AUBO_SPEECH_WAKEUP_ENGINE`，同时写入 `speech_dist/.env` 保持两端同源）。

## 盒子端推理（speech_dist）

### 架构与部署包

盒子端推理模式：**唤醒/VAD/ASR/TTS 全部在 AI 盒子（aarch64 CPU）上运行**，PC 仅作为客户端连接盒子语音服务（同端口 9765，同一套 `/health`、`/v1/asr`、`/v1/tts`、`/v1/tts/cancel`、`/v1/events` 接口）。与 `bridge_dist`（PC 端推理的音频桥）并列、独立 `.env`、独立部署流程，由前端推理位置切换选择。

- 部署包：`deploy/linux/speech_dist/`（铺平拷贝 `src/embodied_agent/speech/`，import 从 `embodied_agent.speech.xxx` 改为裸 `xxx`）；入口 `box_service.py` → `pc_service.py::run_box_service()`；`playback.py`（本地 aplay 播放与回执追踪）、`log_push.py`（`eai_bridge._WsLogPushSink` 同源铺平拷贝，source=speech）为盒端专有，无 src 对应。
- 推理配置差异：`provider=cpu`（`AUBO_SPEECH_ASR_PROVIDER=cpu`）、ASR 线程数 4；**盒端 `.env` 现配置 `AUBO_SPEECH_WAKEUP_ENGINE=kws`**（代码默认 azure，`speech_dist/.env` 覆盖；GUI 切换唤醒引擎会把 `speech_dist/.env` 一并写同）。
- systemd 用户服务：`eai-speech.service`（与 `eai-bridge.service` `Conflicts` 互斥，两服务抢同一麦克风/喇叭，绝不同时运行）。
- 模型独立存放盒子 `~/MyProj/speech_models/`（`asr/`、`speech_resources/`、`tts/zh/`、`kws/`、`speech/` 应答 WAV），重部署代码不清模型。
- 固定播报素材：`__file__:` 请求原路径不存在时，按文件名映射到盒端 `SpeechConfig.assets_dir`（`~/MyProj/speech_models/speech/`），禁止把 PC 路径当盒端文件系统路径。

### 部署与模型同步

- **CLI 一键部署**：`python deploy/linux/remote_deploy.py <user>@<box-ip> deploy --package speech`（`--package` 选 bridge|speech，默认 bridge；`--force-models` 强制全量重传模型）。运维子命令 `status/logs/start/stop/restart/uninstall` 同 bridge。
- **GUI 部署**：`POST /api/eai_box/deploy`（请求体含 `ip/user/password/package`，speech 走 `SpeechBoxDeployer`）；部署为后台任务，`GET /api/eai_box/deploy-status` 轮询 `{steps, running, result}`；`POST /api/eai_box/start|stop|status` 按包操作 systemd。
- **模型增量同步**：`gui/ops/model_sync.py` SHA-256 manifest 增量同步（`build_model_sources` 唯一来源，SFTP 后端 `SftpSyncBackend`；CLI ssh/scp 后端在 remote_deploy.py），首次全量约 1GB，之后只传缺失/变化文件。
- **网络策略**：盒子无外网，安装依赖一律强制走 PC 代理（`proxy.py :18080`，自动拉起/自动关），部署完成从 PC 侧请求盒子 `/health` 验证。
- 同步纪律：改 `src/embodied_agent/speech/` 对应文件必须同 PR 手工同步 `speech_dist/`（清单见 `speech/AGENTS.md`「改代码必须同步部署包」）。

### 推理位置切换

- **配置**：`speech_inference_location=pc|box`（`AppConfig`，`.env` 持久化）+ 盒子 IP `speech_box_ip`；`speech_url` 由 `net/speech_endpoints.py::SpeechEndpoints` 派生（pc = `http://127.0.0.1:9765`，box = `http://<box_ip>:9765`）。
- **GUI 契约**：`GET /api/speech/inference-location` 返回 `{ok, location, box_ip, speech_url}`；`POST` 请求 `{location, box_ip}`，切盒子端先探测 `http://<box_ip>:9765/health`，未就绪返回 `{ok:false, code:"BOX_NOT_READY"}` 且不改配置；成功后 `App.vue` 以服务端返回的 `location`/`box_ip` 更新 saved，地址经 `GuiServer.commit_config` 热应用到 `SpeechClient`。
- **切换事务**（`ops/speech/location.py::InferenceLocationSwitcher`）：
  - 切盒子端：先探测盒子 `/health`，就绪后**先 commit 后 stop** 本地服务（停失败无害）；
  - 切 PC 端：**先 start 本地服务后 commit**（起不来则配置不动，仍指向盒子）；commit 失败回滚停止已起服务。
- **部署包与位置联动**：`LOCATION_PACKAGES = {"pc": "bridge", "box": "speech"}`，盒子 systemd 服务名 `{"bridge": "eai-bridge.service", "speech": "eai-speech.service"}`（`ops/speech/location.py` 唯一映射表）；EAI_BOX 面板部署按钮按当前推理位置选目标包。

## 语音交互完整流程

```
用户说"小具同学"
    │
    ▼
[语音服务] 唤醒引擎命中（默认 Azure，可切 sherpa-onnx KWS）→ 发布 wakeup.detected
    │                              播放预合成回复"我已就绪，请下达指令"
    ▼
[语音服务] VAD 检测到 speech_start → 录音
    │
    ▼
[语音服务] VAD 检测到 speech_end → ASR 解码 → 先 unload_asr → 发布 asr.final
    │
    ▼
[Agent] 收到 asr.final
    │
    ▼
[Agent → AI] 意图判断（0=停止，1=任务一，2=任务二，3=其他，4=复位）
    │
    ├── 任务一/二：speak("开始执行...") → 等 tts.finished → execute_taskX()
    ├── 停止：speak("已停止...") + robot 急停/释放/回原点
    ├── 复位：机器人复位 + 状态回到 IDLE，开启新一轮任务
    └── 其他/没听清：speak_file(not_clear.wav)
```

**唤醒后自动开启新一轮监听**：处理完一条指令后 `_wakeup_enabled = True`，用户可再次说唤醒词。

> 上述链路在盒子端推理时同样成立：唤醒/VAD/ASR/TTS 全部在盒子本地完成，Agent 的
> `SpeechClient` 只是把地址指向盒子（`speech_url = http://<box-ip>:9765`）。

## 意图判断（Agent 侧）

Agent 把 ASR 文本送给大模型做五分类：

- `0`：停止/取消
- `1`：任务一（场景识别）
- `2`：任务二（智能装配）
- `3`：其他/闲聊/没听清/不确定
- `4`：复位（重新开始新一轮）

大模型被强制禁止思考、禁止解释，直接输出单个数字。输出 `3` 或无法解析时进入关键词模糊匹配兜底，仍失败则播放预合成语音"小具没有听清楚，请再讲一遍"。

Agent 侧解析（`src/embodied_agent/ai/client.py`）：取输出中最后一个 `0/1/2/3/4`，映射为 `stop`/`task1`/`task2`/`unknown`/`reset`。

详见 `src/embodied_agent/ai/prompts.py` 与 `src/embodied_agent/ai/client.py`。

## 预合成语音文件

高频固定语句提前合成为 WAV，跳过 Piper 实时合成，降低延迟。PC 服务通过 `TTSRequest.text = "__file__:<path>"` 直接播放。

```
assets/speech/
├── wakeup_reply.wav          # "我已就绪，请下达指令"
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
# 语音服务监听（HTTP 与 WS 同一 uvicorn 单端口 9765）
AUBO_SPEECH_PC_HOST=0.0.0.0
AUBO_SPEECH_PC_HTTP_PORT=9765   # 唯一字面来源 net/speech_endpoints.py::SPEECH_HTTP_PORT
AUBO_SPEECH_PC_PORT=9000        # 历史 WS 端口，当前无消费方，勿据此改桥接地址
AUBO_SPEECH_LOG_INGEST_PORT=8081  # 盒子日志推送接收端口（GUI 侧监听）

# 盒子连接目标（bridge 连回 PC 的地址，部署时自动 patch 为 PC IP）
AUBO_SPEECH_BRIDGE_TARGET_HOST=192.168.1.153

# 唤醒引擎（azure / kws，默认 azure；GUI /api/speech/env 切换并同步两端 .env）
AUBO_SPEECH_WAKEUP_ENGINE=azure
AUBO_SPEECH_KWS_THRESHOLD=0.4
AUBO_SPEECH_KWS_NUM_THREADS=2
AUBO_SPEECH_KWS_PRECISION=fp32    # fp32 / int8（.int8.onnx 量化模型）

# ASR（sherpa-onnx Qwen3-ASR）
AUBO_SPEECH_ASR_PROVIDER=cuda     # cpu / cuda / tensorrt；盒子端固定 cpu
AUBO_SPEECH_ASR_NUM_THREADS=2
AUBO_SPEECH_ASR_IDLE_UNLOAD_S=0.0   # >0 解码后先卸载再返回；0 显存常驻

# TTS
AUBO_SPEECH_TTS_LENGTH_SCALE=1.05
AUBO_SPEECH_TTS_NOISE_SCALE=0.6
AUBO_SPEECH_TTS_NOISE_W=0.75

# VAD
AUBO_SPEECH_VAD_THRESHOLD=0.5
AUBO_SPEECH_VAD_MIN_SPEECH_MS=128
AUBO_SPEECH_VAD_MIN_SILENCE_MS=800

# 唤醒应答
AUBO_SPEECH_WAKEUP_REPLY_PATH=./assets/speech/wakeup_reply.wav
```

## 文件结构

```
src/embodied_agent/speech/
├── __init__.py
├── audio_io.py               # 音频采集/播放基类（AudioIO / CaptureAudioIO）
├── backoff.py                # 指数退避节拍器（两处 WS 重连共用）
├── config.py                 # SpeechConfig（AUBO_SPEECH_* 环境变量）
├── eai_bridge.py             # EAI_BOX 音频桥（bridge_dist 部署源，盒子端运行）
├── protocol.py               # WebSocket / HTTP 消息协议
├── client/                   # Agent 端消费面（cli/gui/agent 任务消费，部署包不拷贝）
│   ├── client.py             # SpeechClient：事件流 / TTS / 断线重连
│   ├── announcer.py          # Announcer：Agent 层播报唯一入口（FIFO 串行队列）
│   └── health_probe.py       # /health 就绪探针唯一实现（probe_speech_health）
├── pc/                       # PC 推理服务（speech_dist 部署源）
│   ├── pc_service.py         # PC 语音服务主程序（FastAPI，SpeechPipeline）
│   ├── session.py            # RealtimeSession（VAD 分句）
│   ├── vad.py                # SileroVAD ONNX 封装
│   └── bridge.py             # BridgeConnection（PC 侧 WS 桥接，PCM 分片+超时+重发）
└── engines/
    ├── base.py               # 唤醒引擎基类 + create_wake_word_engine 工厂
    ├── azure_wakeup.py       # Azure Keyword（含 feeder 线程隔离）
    ├── kws_wakeup.py         # sherpa-onnx KWS（中文关键词，纯 CPU）
    ├── qwen3_asr.py          # sherpa-onnx Qwen3-ASR
    └── piper_tts.py          # Piper CPU TTS

deploy/linux/
├── bridge_dist/              # PC 端推理的盒子音频桥（自包含包）
└── speech_dist/              # 盒子端推理的完整语音服务（自包含包，box_service.py 入口）
```

## 事故根因与演进

### 终局定案：Windows PIPE 阻塞 stderr 写，冻结事件循环

2026-07-25 前后语音服务出现多次偶发"黑洞"：HTTP/WS 无响应、`wake.process` 阻塞 59~304 秒、TTS 发送卡住、盒子 chunk gap。排查历经四轮：

1. 最初怀疑 GPU `cudaFree`（ASR 卸载时等待 GPU kernel）与 Wi-Fi 省电/TCP 重传。
2. 布控 `_loop_watchdog` 后第四次复现，栈转储显示事件循环主线程卡在：
   ```
   loguru\_simple_sinks.py write
   ← pc_service.py _do_agent_tts 的 logger.info(...)
   ```
3. 根因：`gui/ops/speech/service.py` 用 `subprocess.Popen(stdout=PIPE, stderr=PIPE)` 启动语音服务但**从不读取管道**；Windows 管道缓冲区满后，子进程 loguru 写 `stderr` 永久阻塞，子进程事件循环被冻结。
4. 此前加的诊断日志越多，缓冲区满得越快；终端手动启动（stderr=控制台）不犯病，只有 GUI 启动才犯，与使用路径完全吻合。

**修复**：`start()` 改用 `spawn_with_file_log()` 把 stdout/stderr 重定向到文件；`gui/ops/eai_deploy.py` 的 `ensure_pc_proxy` 同款修复。

**历史结论修正**：此前归因于 GPU `cudaFree` 和 Wi-Fi/TCP 的两轮推断均被 `loop_dump` 栈转储推翻；三次播放事故实为同一根因。ASR 先卸载后返回等改动属于防御性优化，保留无害。

### Azure 唤醒黑洞修复

SDK `PushAudioInputStream.write()` 在识别会话结束时偶发阻塞 87~116 秒。修复：引入 feeder 线程 + 有界队列，让 write 阻塞与主事件循环解耦。详见[唤醒引擎](#唤醒引擎azure-keyword默认-sherpa-onnx-kws)。

### ASR 显存释放演进

- 最初：ASR 闲置 2 秒自动 unload，与 LM Studio 共享 GPU 时 `cudaFree` 被放大。
- 第二轮：改为 GPU 利用率闸门，忙时推迟释放。
- 第三轮：改为解码后立即 unload + GPU 闸门。
- 第四轮（当前）：**先卸载显存再发布 `asr.final`**，默认关闭（`asr_idle_unload_s=0.0`）。作为保险方案保留，等待后续独立 worker 进程方案彻底隔离 CUDA 析构。

## 与其他模块的接口

| 调用方 | 调用/接收 | 说明 |
|--------|-----------|------|
| Agent 主控 | `speech.on_asr_result(cb)` | 监听用户语音指令 |
| Agent 主控 | `speech.speak(text)` | 任务中播报动态内容 |
| Agent 主控 | `speech.speak_file(path)` | 播放预合成固定语句 |
| Agent 主控 | `speech.wait_for_tts_done()` | 等播报完成再执行下一步 |
| Agent 主控 | `speech.cancel_speak()` | 紧急打断播报 |
| Agent 主控 | `speech.on_connection_change(cb)` | 监听语音服务连接状态 |
| AI 模块 | `recognize_intent(text)` | 接收 ASR 文本做意图判断 |
| GUI | `LocalSpeechServiceManager.start/stop/status` | 启停本地语音服务 |
| GUI | `GET/POST /api/speech/inference-location` | 推理位置切换（PC 端 / 盒子端） |
| GUI | `GET/POST /api/speech/env` | 唤醒引擎切换（azure / kws） |
| GUI | `POST /api/eai_box/deploy`（`package=speech`） | 一键部署盒子端推理包 + 模型同步 |
