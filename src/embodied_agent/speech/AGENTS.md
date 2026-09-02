# speech/ — 语音模块

一句话定位：语音推理位置双模式（ADR 0008）——PC 端推理（当前模式，语音全链路在 PC 完成，EAI_BOX 只做麦克风采集上传与 PC 音频播放，两端经 WebSocket 桥接）与盒子端推理（语音全链路在 AI 盒子 CPU 上运行，代码见 `deploy/linux/speech_dist/`，部署包说明见 [`../../../deploy/AGENTS.md`](../../../deploy/AGENTS.md)）。

## 文件地图

结构：`client/`（Agent 端消费面）与 `pc/`（PC 推理服务，speech_dist 部署源）两个子包 + 顶层跨上下文共享层；`eai_bridge.py`（bridge_dist 部署源）留顶层；各 `__init__.py` 均零 re-export。

### client/ — Agent 端消费面（消费方 = cli/gui/agent 任务，部署包不拷贝）

- `client/client.py` — SpeechClient：连 PC 服务的 WS 事件流（/v1/events）+ HTTP TTS（/v1/tts），断线指数退避自动重连。只读观测 `base_url`/`ws`/`reconnect_pending`/`is_connected`；事件面 `listen(ws)`/`dispatch_loop()`；连接面 `connect()`/`connect_once()`/`set_connected()`/`disconnect()`/`apply_config()`；TTS 观测 `tts_event`/`tts_request_id`（`wait_for_tts_done` 按 request_id 精确匹配）；构造可注入 `http_client`/`reconnect_backoff_s`（均带默认值，cli.py 唯一构造点）
- `client/announcer.py` — Announcer：Agent 层播报唯一入口。内部 `asyncio.Queue` + 惰性消费协程，逐条 `speak`/`speak_file` 并 `wait_for_tts_done`，FIFO 串行零重叠；`announce`/`announce_file` 入队即返（运动不等播报）；`announce_and_wait`/`announce_file_and_wait` 供必须等播完的收口场景；`wait_idle` 等队列排空；`cancel()` 清队列 + 掐在途，经 `_epoch` 代际计数处理「speak HTTP 在 cancel 途中落地」竞态（worker 发现代际变化补发第二次 `cancel_speak`，在途必断）；`close()` 停消费协程。业务代码不直接调 `SpeechClient.speak`
- `client/health_probe.py` — `/health` 就绪探针唯一实现：`probe_speech_health`（async）/ `probe_speech_health_sync`，统一解析 `{ready, checks}` 产出结构化 `SpeechHealth`（reachable/ready/msg/明细）；msg 措辞按场景预设（`WORDING_*`，前端直接展示）；`make_speech_probe(connected, *, url, client=None)` 适配器工厂返回 `SpeechProbe`（async `__call__()` → `(ok, message)`：WS 已连接捷径 + HTTP 兜底），供 GUI 健康监控描述符表装配，`close()` 释放 httpx client；健康监控/语音服务管理/盒子部署验证各调用点各传各的措辞与超时

### pc/ — PC 推理服务（speech_dist 部署源）

- `pc/pc_service.py` — PC 语音服务（FastAPI）：唤醒/VAD/ASR/TTS 编排 + 对 Agent 的 API：`/health`、`/v1/asr`、`/v1/tts`、`/v1/tts/cancel`、WS `/v1/events`、WS `/v1/audio`（单端口 uvicorn 承载 HTTP+WS）+ 统一 JSONL 日志 sink；模块级 `get_config()`/`get_pipeline()` 只读访问器、`configure_logging`
- `pc/session.py` — RealtimeSession：PCM 流经 VAD 切分为语音段
- `pc/vad.py` — SileroVAD 封装（ONNX Runtime）
- `pc/bridge.py` — BridgeConnection（PC 侧）：WS 生命周期 + PCM 16KB 分片发送（5s 单次超时 × 整段 3 次重发，失败关连接）+ 播放 seq 追踪与完成等待

### 顶层与 engines/ — 跨上下文共享层

- `eai_bridge.py` — EAI_BOX 桥接入口：麦克风采集 → WS 发 PC；PC 音频 → 本地 aplay 播放；日志经 WS 推到 PC 日志 ingest 端口
- `protocol.py` — WS/HTTP 消息模型（pydantic）：BridgeHello / PlaybackControl / AgentEvent / Asr·Tts 请求响应（含 TtsCancelRequest）
- `config.py` — SpeechConfig：环境变量配置，前缀 `AUBO_SPEECH_`；模型根目录 `speech_models/`；`pc_http_port` 字段默认值引用 `net/speech_endpoints.py::SPEECH_HTTP_PORT`（服务绑定侧端口唯一字面来源）
- `audio_io.py` — sounddevice 采集/播放封装（AudioIO / CaptureAudioIO）
- `backoff.py` — `Backoff` 指数退避节拍器：失败翻倍、成功复位、封顶 cap；语音侧两处 WS 重连循环（SpeechClient 控制通道、EAI_BOX 日志推送 sink）共用；部署包 `speech_dist/log_push.py` 是其铺平内联展开（无法 import src，退避参数须人工对齐）
- `engines/base.py` — WakeWordEngine 抽象 + 工厂 `create_wake_word_engine()`（"azure" / "kws"，由 `SpeechConfig.wakeup_engine` 选择，默认 azure）
- `engines/kws_wakeup.py` — KwsWakeWord：sherpa-onnx KWS 唤醒引擎（中文关键词检测，拼音建模，纯 CPU；Windows 需预加载 onnxruntime DLL）
- `engines/azure_wakeup.py` — AzureKeywordWakeWord：Azure 关键词唤醒引擎
- `engines/qwen3_asr.py` — Qwen3ASR 识别引擎（sherpa-onnx）
- `engines/piper_tts.py` — PiperTTS 离线 TTS 引擎

## 公开接口面

语音核心对象的公开可测表面（供测试锁接口，不锁私有；src 与 deploy 副本同 PR 同步）：

- `pc/pc_service.py::SpeechPipeline`：公开方法 `do_agent_tts` / `unload_asr` / `play_wakeup_reply` / `send_pcm_to_bridge` / `cancel_tts` / `on_playback_done` / `load_wakeup_reply(path_str)`（构造时若配置 `wakeup_reply_path` 亦调用）；只读快照 `wakeup_enabled` / `vad_suppress_until` / `last_chunk_ts`；构造注入 `wakeup_enabled=True` / `monotonic=time.monotonic` / `send_retry_backoff_s=None`。注意：三个构造参数为 **src 专属**——盒端 `speech_dist/pc_service.py` 无 WS 桥接发送路径（本地 aplay 播放），盒端 `__init__` 构造签名自此处显式分叉（传输层差异，非漏同步）。
- `audio_io.py::AudioIO`：`playback_callback` 公开（sounddevice 播放回调契约）、`play_queue_size` 只读快照。
- `engines/azure_wakeup.py::AzureKeywordWakeWord`：`queue_size` 只读快照、`close()` 生命周期收尾（幂等）。
- `engines/qwen3_asr.py::Qwen3ASR`：`is_loaded` 只读快照（识别器是否已加载；初始化失败/卸载后为 False，供服务层区分「引擎失败」与「正常空识别」，须在 `unload_asr()` 之前读取）。
- `eai_bridge.py`：`EaiAudioBridge.playing` 只读快照、`AplayPlayer.buffer_len` 只读快照、`_WsLogPushSink` 的 `next_entry` / `started` / `queue_size` 公开（类名保持私有，`speech_dist/log_push.py::WsLogPushSink` 同名同步）。

## 关键约定

- **改代码必须同步部署包**：盒子实际跑的是自包含部署包，不是本目录。改动以下任一源文件必须同 PR 同步对应部署包同名文件（铺平拷贝、去子包层级，import 从 `embodied_agent.speech.xxx` 改为裸 `xxx`）：
  - `deploy/linux/bridge_dist/`（PC 端推理的音频桥）：同步 `eai_bridge.py` / `audio_io.py` / `config.py` / `protocol.py`；
  - `deploy/linux/speech_dist/`（盒子端推理的完整语音服务）：同步 `pc/pc_service.py` → speech_dist/pc_service.py、`pc/session.py` → session.py、`pc/vad.py` → vad.py，以及 `config.py` / `protocol.py` / `audio_io.py` / `engines/*.py`（`box_service.py`、`playback.py` 为盒子端专有，无 src 对应文件；`log_push.py` 为 `eai_bridge.py::_WsLogPushSink` 的同源铺平拷贝，仅 source 字段不同）。
- **KWS 配置与模型单一来源**：`AUBO_SPEECH_KWS_PRECISION`（`fp32` / `int8`，默认 `fp32`）控制 sherpa-onnx KWS 用 fp32 还是 `.int8.onnx` 量化模型。KWS 模型目录名、模型文件名、就绪检查口径以 `engines/kws_wakeup.py` 的 `KWS_MODEL_DIR_NAME`、`kws_model_files(precision)`、`kws_required_files(precision)`、`kws_model_ready(...)` 为唯一来源（pc_service 健康检查、gui 就绪检查、模型同步清单、kws/ 评估脚本全部引用）；`deploy/linux/speech_dist/engines/kws_wakeup.py` 是其铺平拷贝，随同步纪律更新。
- **固定播报素材路径**：`SpeechPipeline` 收到 `__file__:` 请求时，先按原路径读取；原路径不存在时统一取文件名映射到本服务 `SpeechConfig.assets_dir`。PC 默认 `assets/speech/`，盒端默认 `~/MyProj/speech_models/speech/`（部署时经模型 manifest 增量同步），禁止把 PC 路径直接当盒端文件系统路径。
- **同步后部署**：`python deploy/linux/remote_deploy.py <user>@<box-ip> deploy` 一键重推（或手动 `scp -r deploy/linux/bridge_dist`），详见 `deploy/linux/README.md`；盒子无外网，`setup.sh` 自动走 PC 18080 代理装依赖。
- **端口约定**（`AUBO_SPEECH_` 前缀，部署包 .env 由 PC 编辑后随部署下发）：PC 语音服务单端口 8765（HTTP 与 WS 同端口）；日志 ingest 8081（PC 侧 GUI 监听，接收 EAI_BOX 日志推送）；`BRIDGE_TARGET_HOST` 为 PC IP，部署时自动 patch。8765 的唯一字面来源是 `net/speech_endpoints.py::SPEECH_HTTP_PORT`（`SpeechConfig.pc_http_port` 默认值引用它），客户端侧 URL 一律经 `net/speech_endpoints.py::SpeechEndpoints` 派生，不各自硬编码；`SpeechConfig.pc_port`（默认 9000）当前无消费方，勿据此改桥接地址。

## 注意事项

- 桥接发送黑洞（`pc/bridge.py` 头注）：Wi-Fi 丢包会让单个大帧 send 阻塞数十秒——PCM 必须走 BridgeConnection 的分片+超时+重发，不裸 `ws.send` 大帧。
- 播放回执按 seq 精确匹配（playback_start 下发、playback_done 回显），防连续播报串话；TTS 侧另按 request_id 匹配 tts.finished。
- 推理引擎（onnxruntime/sherpa-onnx/piper 等）均为可选依赖，import 失败延迟到使用时抛错；bridge_dist 不含任何推理库，不把项目依赖塞进它的 requirements.txt。
