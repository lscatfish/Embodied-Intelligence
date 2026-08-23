# 2026-08-23 speech 域插拔化波 2：SpeechPipeline 双副本 + 音频面接口化（#790）

## 背景

#685 登记 speech 域绑定存量；#790 定稿 3 波切分。本 PR 为**波 2（最大风险区）**：
SpeechPipeline/audio_io/azure_wakeup/eai_bridge 在 deploy 包有手工维护的同构副本
（speech_dist/bridge_dist），任何 src 改动必须同 PR 同步副本，交付前逐对 diff 校验。

## 修改文件

生产（src 与 deploy 副本成对改，语义零变化）：

- `src/embodied_agent/speech/pc_service.py` + `deploy/linux/speech_dist/pc_service.py`
- `src/embodied_agent/speech/audio_io.py` + `deploy/linux/bridge_dist/audio_io.py` + `deploy/linux/speech_dist/audio_io.py`（三副本逐字节同）
- `src/embodied_agent/speech/engines/azure_wakeup.py` + `deploy/linux/speech_dist/engines/azure_wakeup.py`
- `src/embodied_agent/speech/eai_bridge.py` + `deploy/linux/bridge_dist/eai_bridge.py`
- `deploy/linux/speech_dist/log_push.py`（_WsLogPushSink 同源铺平副本）

测试（11 文件，~46 处行为锁，九条红线逐条对账）：

- test_gap_attribution / test_asr_unload_after_decode / test_playback_send /
  test_box_speech_pipeline / test_pc_service_http / test_pc_service_logging /
  test_audio_io / test_azure_wakeup / test_eai_bridge / test_backoff / test_box_log_push

文档：`src/embodied_agent/speech/AGENTS.md`、`deploy/AGENTS.md`

## 新增/变更的功能点

### SpeechPipeline（src+盒端同步）

- 公开化：`do_agent_tts`（原 `_do_agent_tts`）、`unload_asr`（原 `_unload_asr`）、
  `play_wakeup_reply`（原 `_play_wakeup_reply`）、`send_pcm_to_bridge`（src `_send_pcm_to_bridge`，
  委托薄层直接公开）
- 只读快照：`wakeup_enabled` / `vad_suppress_until` / `last_chunk_ts`（src 与盒端都加，
  gap/抑制窗口断言走公开面）
- 构造新增 additive 参数：`wakeup_enabled=True`（预置「唤醒已关」走构造注入）、
  `monotonic=time.monotonic`（时钟注入，gap 归因测试控制块间 gap）、
  `send_retry_backoff_s=None`（透传 BridgeConnection）；**删除 `_SEND_RETRY_BACKOFF_S` 向后兼容 property**
- `load_wakeup_reply(path_str)` 公开加载方法（构造时若配置 `wakeup_reply_path` 亦调用）——盒端测试
  `_wakeup_reply` 预置改走该方法
- 模块级：新增 `get_pipeline()` 公开只读访问器（同款 `get_config()` 先例）、
  `_configure_logging` → `configure_logging`

### AudioIO/CaptureAudioIO（三副本逐字节同步）

- `playback_callback` 公开化（原 `_playback_callback`，sounddevice 回调契约公开事件）
- `play_queue_size` 只读快照

### AzureKeywordWakeWord（双副本同步）

- `queue_size` 只读快照（原 `_feed_queue.qsize`）
- `close()` 生命周期方法（收编 `__del__` 直写收尾；feeder 正阻塞 `stream.write` 时
  `acquire(timeout=0.5)` 拿不到锁即放弃，避免 close 挂起）；`__del__` 委托 `close()`

### EaiAudioBridge/AplayPlayer/_WsLogPushSink（eai_bridge + log_push）

- `EaiAudioBridge.playing` 只读快照、`AplayPlayer.buffer_len` 只读快照
- `_WsLogPushSink`：`next_entry`（原 `_next_entry`）/ `started` / `queue_size` 公开化；
  `speech_dist/log_push.py::WsLogPushSink` 铺平副本同步同名

### 测试改写形态选择（预置写 → 公开入口逐处登记）

| 预置写 | 形态选择 |
|------|------|
| gap `_wakeup_enabled=False` + `_vad_suppress_until` | 构造注入 `wakeup_enabled=False`；VAD 走 mock 的 silence 无副作用，不再预置抑制窗口 |
| gap `_last_chunk_ts` 拨动 | 时钟注入 `monotonic=FakeClock`（advance 控制 gap）+ `last_chunk_ts` 公开快照断言 |
| asr_unload `_wakeup_enabled=False` | 构造注入 `wakeup_enabled=False` |
| playback_send `_SEND_RETRY_BACKOFF_S=0` | 构造注入 `send_retry_backoff_s=0.0` |
| box `_wakeup_reply` 预置 | 公开 `load_wakeup_reply(path_str)`（复用 fixture 的 not_clear.wav） |
| box `_play_wakeup_reply()` | 公开 `play_wakeup_reply()` |
| azure `_detected_event.set()` | 经 fake SDK 注册的 recognized 回调触发命中路径（不触碰私有） |
| azure `_stream.write` 阻塞注入 | `PushAudioInputStream` patch 为 MagicMock 实例，经其 `.return_value` 受控 stream |
| azure `_feeder_stop.set()` | `close()` |
| sink `_sender_task` / `_next_entry` | `started` / `next_entry` 公开 |
| box log sink `_queue.maxsize`/`_queue.full()`/`_sender()` | `queue_size` + `start()`/`stop()` 公开生命周期 |

## 测试结果

- `tests/embodied_agent/speech/`：99 passed, 16 skipped（模型/环境守卫，既有）
- 全量 `uv run pytest tests/ -v`：**1961 passed / 35 skipped / 0 failed**（交付前两次复跑确认，最后一次 30.7s）
- 全量曾出现一次 `tests/simulator/` 8 个时序/端口类测试瞬时失败（xdist 并行抖动，
  与本次 speech 改动零文件面重叠），立即重跑两次均全绿
- 副本 diff 校验：audio_io 三副本逐字节同；azure_wakeup 双副本仅 import 差异（既有基线结构）；
  eai_bridge src↔bridge_dist 仅 import 差异 + 既有 `_WsLogPushSink` 漂移；pc_service src↔speech_dist 仅传输层差异

## 遗留问题 / 偏离

- **发现既有漂移（非本次引入）**：`bridge_dist/eai_bridge.py` 的 `_WsLogPushSink` 仍是
  #420 之前的旧版（0.1s 忙轮询、无 task 引用/stop），与 src 及 speech_dist/log_push.py 的新版
  事件等待版不一致。本 PR 未修（不在波 2 范围，改动部署副本行为需单独决策），仅同步
  `playing`/`buffer_len` 两个新公开面；建议开票跟进。
- `test_pc_service_logging` 仍 import 私有类 `_JsonFileSink`（isinstance 接线身份断言）——
  #790 计划未列公开化，保留并登记留档。
- 盒端与 src SpeechPipeline 公开面命名不对称（`playback` 抽象 vs 裸 `bridge`）——
  #790 定稿「不做」清单，登记留档。
- log_push 内联退避参数对齐（#420 既有登记）不动。
