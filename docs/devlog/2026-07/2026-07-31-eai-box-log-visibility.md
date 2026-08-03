# 2026-07-31 EAI_BOX 日志可见性修复（issue #101）

分支：`fix/eai-box-log-visibility`

## 背景

排查 issue #100（EAI_BOX bridge 周期性崩溃 code 1005）时发现日志系统四项缺陷（详见 #101）：

1. bridge 崩溃 traceback 不进推送日志：`run_eai_bridge()` 仅 `except KeyboardInterrupt`，未捕获异常走 Python 默认 excepthook（stderr），不进 loguru，`_WsLogPushSink` 收不到 -> 前端看不到崩溃原因。
2. 盒子推送日志时间戳用墙钟：`_WsLogPushSink` 用 `datetime.now()`，盒子墙钟未校准会跳变（07-30 -> 06-05/06-06），无法与 PC 日志按时间对齐。
3. gap 日志不归因：`on_bridge_pcm` 用单一 `_last_chunk_ts`，重连后首个包算出"距上个连接最后一个包"的巨大 gap（如 379s），与真实连接内卡顿混淆。
4. `loop_dump_*.txt` 每次启动预创建、不冻结也留空文件，堆积在 data/logs。

附：PC 侧已排除（`pc hb alive` 全程不断、无 `wake.process blocked`/cuda/异常），#100 根因在盒子侧，待盒子本机 journal 确认。

## 修改点

### A. 崩溃 traceback 进推送日志
`src/embodied_agent/speech/eai_bridge.py` + `deploy/linux/bridge_dist/eai_bridge.py`（同步）：`run_eai_bridge()` 增加 `except Exception` 捕获，`logger.exception("EAI_BOX bridge crashed")` 后 `raise`。traceback 进 loguru（推送队列 + 默认 stderr sink/journal 兜底），re-raise 保持非零退出码（systemd `Restart=always` 仍重启）。

### B. PC 侧接收时间打戳
`src/embodied_agent/gui/log_ingest.py`：`_handler` 收到 entry 后用 `datetime.now()` 覆盖盒子墙钟 `time` 字段。盒子墙钟不可信，统一用 PC 接收时间，保证与 PC 日志可按时间对齐。

### C. 推送降级到 DEBUG
`eai_bridge.py`（源码 + 部署包）：`logger.add(log_sink, level="INFO")` -> `level="DEBUG"`，保留崩溃前 DEBUG 上下文。部署包心跳 `logger.info("hb alive")` -> `logger.debug`（与源码拉齐，此前两者不同步）。

### D. gap 日志归因（最小侵入，不改业务逻辑）
`src/embodied_agent/speech/pc_service.py`：
- `SpeechPipeline.__init__` 新增 `_bridge_connected_ts: float = 0.0`；
- `audio_bridge` 连接时设置 `_bridge_connected_ts = time.monotonic()` 并重置 `_last_chunk_ts = 0.0`；
- `on_bridge_pcm`：连接后首个包（`_last_chunk_ts == 0`）仅建立时间基准、不计 gap；连接内 `gap > 0.5` 打警告标注"连接内卡顿"。
- 重连死窗由 `Bridge disconnected/connected` 日志覆盖。不改 VAD/ASR/唤醒路径。

### E. loop_dump 空文件清理
`pc_service.py`：`_loop_watchdog` `finally` 中若 `dump_file.tell() == 0`（从未冻结）则 `unlink`，避免堆积空文件。修正 #101 第 5 点认知：空文件非机制故障，是每次启动预创建、不冻结也留存。

### 源码-部署包同步
A/C 改动同步到 `deploy/linux/bridge_dist/eai_bridge.py`，并拉齐此前不同步的心跳级别。

## 测试结果

- 新增 `tests/speech/test_eai_bridge_crash_logging.py`（2 条：崩溃捕获 + re-raise、KeyboardInterrupt 不误报为崩溃）
- 新增 `tests/gui/test_log_ingest_timestamp.py`（2 条：PC 时间覆盖盒子墙钟、多条时间戳单调非递减）
- 新增 `tests/speech/test_gap_attribution.py`（3 条：首包不计 gap、连接内 gap 归因、小 gap 不报）
- 更新 `tests/speech/test_loop_watchdog.py`：无冻结断言改为"不留空文件"（`len(dumps) == 0`）
- 全量 `uv run pytest tests/ -q --continue-on-collection-errors` -> **640 passed, 8 skipped**（4 个 collection error 为 pre-existing 的 `tools/vm_smoke_server/assets/empty_pool.jpg` 缺失，与本次改动无关）
- `uv run ruff check src/ tests/` -> All checks passed

## 遗留

- 真机复测待盒子回归：验证崩溃 traceback 进前端日志、时间戳与 PC 日志对齐、gap 归因生效
- issue #100 根因（bridge 崩溃原因 + systemd 自愈失效）待盒子本机 `journalctl --user -u eai-bridge.service` 确认
- 本次仅修日志可见性，未给 `eai_bridge` 加重连循环（属 #100 范畴）
