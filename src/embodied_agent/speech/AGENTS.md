# speech/ — 语音模块

一句话定位：语音推理位置双模式（ADR 0008）——PC 端推理（现状，语音全链路在 PC 完成，EAI_BOX 只做麦克风采集上传与 PC 音频播放，两端经 WebSocket 桥接）与盒子端推理（语音全链路在 AI 盒子 CPU 上运行，代码见 `deploy/linux/speech_dist/`，本目录为单一事实来源，部署包说明见 [`../../../deploy/AGENTS.md`](../../../deploy/AGENTS.md)）。

## 文件地图

顶层平铺已按运行时上下文收编（issue #936）：`client/`（Agent 端消费面）与 `pc/`（PC 推理服务，speech_dist 部署源）两个子包 + 顶层跨上下文共享层；`eai_bridge.py`（bridge_dist 部署源）留顶层。三个 `__init__.py`（speech / client / pc）均零 re-export。

### client/ — Agent 端消费面（消费方 = cli/gui/agent 任务，部署包不拷贝）

- `client/client.py` — SpeechClient：Agent 端客户端，连 PC 服务的 WS 事件流（/v1/events）+ HTTP TTS（/v1/tts），断线指数退避自动重连。公开契约（issue #790 波 1）：只读观测 `base_url`/`ws`/`reconnect_pending`/`is_connected`，事件面 `listen(ws)`/`dispatch_loop()`，连接面 `connect()`/`connect_once()`/`set_connected()`/`disconnect()`/`apply_config()`，TTS 观测 `tts_event`/`tts_request_id`（`wait_for_tts_done` 按 request_id 精确匹配）；构造可注入 `http_client`/`reconnect_backoff_s`（均带默认值，cli.py 唯一构造点零改动）
- `client/announcer.py` — Announcer：Agent 层播报唯一入口（issue #340）。内部 `asyncio.Queue` + 惰性消费协程，逐条 `speak`/`speak_file` 并 `wait_for_tts_done`，FIFO 串行、零重叠；`announce`/`announce_file` 入队即返，运动不等播报；`announce_and_wait`/`announce_file_and_wait` 供必须等播完的收口场景；`cancel()` 清队列 + 掐在途，并通过 `_epoch` 代际计数处理"speak HTTP 在 cancel 途中落地"竞态，worker 发现代际变化会补发第二次 `cancel_speak`，保证在途必断；`close()` 停消费协程。业务代码不再直接调用 `SpeechClient.speak`，单槽 `request_id` 不变量收敛为本模块机制
- `client/health_probe.py` — `/health` 就绪探针唯一实现（issue #410）：`probe_speech_health`（async）/ `probe_speech_health_sync`，统一解析 `{ready, checks}` 并产出结构化 `SpeechHealth`（reachable/ready/msg/明细）；msg 措辞按场景预设（`WORDING_*`，前端直接展示，措辞不变）；`make_speech_probe(connected, *, url, client=None)` 适配器工厂返回 `SpeechProbe`（async `__call__()` -> `(ok, message)` 两段式：WS 已连接捷径 + HTTP 兜底，语义自 health.py 整体迁入，issue #814），供健康监控描述符表装配，`close()` 释放 httpx client。speech_service、切换探测、部署验证四处调用点各传各的超时/重试

### pc/ — PC 推理服务（speech_dist 部署源）

- `pc/pc_service.py` — PC 语音服务（FastAPI）：唤醒/VAD/ASR/TTS 编排 + 对 Agent 的 HTTP/WS API + 统一 JSONL 日志 sink
- `pc/session.py` — RealtimeSession：PCM 流经 VAD 切分为语音段
- `pc/vad.py` — SileroVAD 封装（ONNX Runtime）
- `pc/bridge.py` — BridgeConnection（PC 侧）：WS 生命周期 + PCM 16KB 分片发送（5s 超时 × 3 次重发）+ 播放 seq 追踪

### 顶层 — 盒子桥接 + 跨上下文共享层

- `eai_bridge.py` — EAI_BOX 桥接入口：麦克风采集 → WS 发 PC；PC 音频 → 本地 aplay 播放；日志经 WS 推到 PC ingest 端口
- `protocol.py` — WS/HTTP 消息模型（pydantic）：BridgeHello / PlaybackControl / AgentEvent / Asr·Tts 请求响应
- `config.py` — SpeechConfig：环境变量配置，前缀 `AUBO_SPEECH_`；模型根目录 `speech_models/`；`pc_http_port` 字段默认值引用下沉到 `net/speech_endpoints.py` 的 `SPEECH_HTTP_PORT` 常量（issue #815 服务绑定侧端口唯一来源，字面量住骨架层）
- `audio_io.py` — sounddevice 采集/播放封装（AudioIO / CaptureAudioIO）
- `backoff.py` — `Backoff` 指数退避节拍器（issue #376/#420）：失败翻倍、成功复位、封顶 cap；语音侧两处 WS 重连循环（SpeechClient 控制通道、EAI_BOX 日志推送 sink）共用，部署 `speech_dist/log_push.py` 是其铺平拷贝（退避参数须人工对齐）
- `engines/base.py` — WakeWordEngine 抽象 + 工厂 `create_wake_word_engine()`（"azure" / "kws"）
- `engines/kws_wakeup.py` — sherpa-onnx KWS 唤醒引擎（中文关键词检测，拼音建模，纯 CPU；Windows 需预加载 onnxruntime DLL）
- `engines/azure_wakeup.py` — Azure 关键词唤醒引擎（临时方案）
- `engines/qwen3_asr.py` — Qwen3-ASR 识别引擎（sherpa-onnx）
- `engines/piper_tts.py` — Piper 离线 TTS 引擎

## 公开接口面（插拔化，issue #790 波 2）

语音核心对象的公开可测表面（供测试锁接口，不锁私有；src 与 deploy 副本同 PR 同步）：

- `pc/pc_service.py::SpeechPipeline`：公开方法 `do_agent_tts` / `unload_asr` / `play_wakeup_reply` /
  `send_pcm_to_bridge`（分别原 `_do_agent_tts`/`_unload_asr`/`_play_wakeup_reply`/`_send_pcm_to_bridge`）、
  `load_wakeup_reply(path_str)`（构造时若配置 `wakeup_reply_path` 亦调用）、只读快照
  `wakeup_enabled` / `vad_suppress_until` / `last_chunk_ts`；构造新增 additive 参数
  `wakeup_enabled=True` / `monotonic=time.monotonic`（时钟注入，gap 归因测试用）/
  `send_retry_backoff_s=None`（透传 BridgeConnection，替代已删除的 `_SEND_RETRY_BACKOFF_S` property）。
  模块级新增 `get_pipeline()` 只读访问器（同款 `get_config()` 先例）、`_configure_logging` 改名
  `configure_logging`。
  注意：三个构造参数（`wakeup_enabled`/`monotonic`/`send_retry_backoff_s`）为 **src 专属**——
  盒端 `speech_dist/pc_service.py` 无 WS 桥接发送路径（本地 aplay 播放）、无需时钟/退避注入，
  故盒端 `SpeechPipeline.__init__` 构造签名自此处显式分叉（传输层差异，非漏同步）。
- `audio_io.py::AudioIO`：`playback_callback` 公开（sounddevice 播放回调契约）、`play_queue_size` 只读快照。
- `engines/azure_wakeup.py::AzureKeywordWakeWord`：`queue_size` 只读快照、`close()` 生命周期收尾
  （幂等，收编原 `__del__` 直写；feeder 正阻塞 `stream.write` 时不等锁）。
- `eai_bridge.py`：`EaiAudioBridge.playing` 只读快照、`AplayPlayer.buffer_len` 只读快照、
  `_WsLogPushSink` 的 `next_entry`（原 `_next_entry`）/ `started` / `queue_size` 公开
  （类名保持私有，`speech_dist/log_push.py::WsLogPushSink` 铺平副本同步同名）。

## 关键约定

- **改代码必须同步部署包**：盒子实际跑的是自包含包，不是本目录。改动以下任一文件必须同步对应部署包同名文件（铺平拷贝，去掉子包层级；import 从 `embodied_agent.speech.xxx` 改为裸 `xxx`，子包路径 `embodied_agent.speech.pc.X` / `embodied_agent.speech.client.X` 一并改为裸 `X`），并在 `docs/devlog/` 记一笔：
  - `deploy/linux/bridge_dist/`（PC 端推理的音频桥）：同步 `eai_bridge.py` / `audio_io.py` / `config.py` / `protocol.py`（四文件均在顶层可寻址路径，条目不变）；
  - `deploy/linux/speech_dist/`（盒子端推理的完整语音服务）：同步 `pc/pc_service.py` → speech_dist/pc_service.py（去子包铺平）、`pc/session.py` → session.py、`pc/vad.py` → vad.py，以及 `config.py` / `protocol.py` / `audio_io.py` / `engines/*.py`（`box_service.py`、`playback.py` 为盒子端专有，无 src 对应文件；`log_push.py` 是 `eai_bridge.py::_WsLogPushSink` 的同源铺平拷贝——仅 source 字段不同，退避参数须与 `backoff.py::Backoff` 默认值人工对齐，issue #420）。
- **KWS 配置与模型文件单一来源**：`AUBO_SPEECH_KWS_PRECISION`（`fp32` / `int8`，默认 `fp32`）控制 sherpa-onnx KWS 使用 fp32 还是 `.int8.onnx` 量化模型。KWS 模型目录名、模型文件名、就绪检查口径以 `src/embodied_agent/speech/engines/kws_wakeup.py` 中的 `KWS_MODEL_DIR_NAME`、`kws_model_files(precision)`、`kws_required_files(precision)`、`kws_model_ready(...)` 为唯一来源；`deploy/linux/speech_dist/engines/kws_wakeup.py` 是其铺平拷贝，须随上述同步纪律同步更新。
- **固定播报素材路径**：`SpeechPipeline` 收到 `__file__:` 请求时，先兼容服务端可直接访问的原路径；原路径不存在时，把 Windows/Unix 路径统一取文件名并映射到本服务的 `SpeechConfig.assets_dir`。PC 默认 `assets/speech/`，盒端默认 `~/MyProj/speech_models/speech/`（由既有模型 manifest 增量同步），禁止把 PC 路径直接当盒端文件系统路径。
- **同步后部署**：用 `python deploy/linux/remote_deploy.py <user>@<box-ip> deploy` 一键重推（或手动 `scp -r deploy/linux/bridge_dist`），详见 `deploy/linux/README.md`；盒子无外网，`setup.sh` 自动走 PC 18080 代理装依赖。
- **端口约定**（`AUBO_SPEECH_` 前缀，bridge_dist/.env 由 PC 编辑后随部署下发）：PC WS 9000 / HTTP 8765 / 日志 ingest 8081；`BRIDGE_TARGET_HOST` 为 PC IP，部署时自动 patch。HTTP 8765 的唯一字面来源是 `net/speech_endpoints.py::SPEECH_HTTP_PORT`（`SpeechConfig.pc_http_port` 默认值引用它），客户端侧 URL 一律经 `net/speech_endpoints.py::SpeechEndpoints` 派生（issue #410/#815），不再各自硬编码。

## 注意事项

- 桥接发送黑洞教训（`pc/bridge.py` 头注）：Wi-Fi 丢包会让单个大帧 send 阻塞数十秒——PCM 必须走 BridgeConnection 的分片+超时+重发，不要裸 `ws.send` 大帧。
- 播放回执按 seq 精确匹配（playback_start 下发、playback_done 回显），防连续播报串话；TTS 侧另按 request_id 匹配 tts.finished。
- 推理引擎（onnxruntime/sherpa-onnx/piper 等）均为可选依赖，import 失败延迟到使用时抛错；bridge_dist 不含任何推理库，不要把项目依赖塞进它的 requirements.txt。
