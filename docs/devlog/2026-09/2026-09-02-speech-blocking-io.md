# 2026-09-02 speech 事件循环内阻塞 I/O 修复（issue #1056）

## 背景与核实

issue #1056（building 侧扫描存疑票，票面自述已修正夸大）经代码独立核实：**属实**——两处同步阻塞 I/O 均在 asyncio 事件循环热路径上，违反仓库强制规则「禁止在事件循环中调用阻塞 I/O」，且每场赛事每次播报必经：

- **盒子端 `EaiAudioBridge._recv_control` playback_end 分支**（`src/embodied_agent/speech/eai_bridge.py` + `deploy/linux/bridge_dist/eai_bridge.py`）：同步调 `AplayPlayer.finish()`——`tempfile.mkstemp` + `wave.open` 写整段 PCM（固定素材最大 153KB，Piper 长播报数百 KB）+ `subprocess.Popen` fork/exec（ARM 板开销最大一步）。阻塞期同进程 `_send_mic`（麦克风上行）、`_heartbeat`、`_WsLogPushSink._sender` 全部停摆。
- **PC 端 `SpeechPipeline.do_agent_tts` `__file__:` 分支**（`src/embodied_agent/speech/pc/pc_service.py` + `deploy/linux/speech_dist/pc_service.py`）：同步 `_load_wav_file` 读整段 WAV，而紧邻的 synthesize 分支已走 `run_in_executor`，同函数两分支不一致（且模块内 `dump_asr_debug_wav`/`asr.decode`/`tts.synthesize` 等 6 处早已确立 executor 纪律，唯这两处同步属遗漏）。

票面两处「量级」描述夸大属实（采集队列 1s 余量、chunk gap 0.5s 阈值、page cache 命中后 1~10ms 读盘——正常工况不触发卡顿），定性为**稳态功能无损下的强制规则违规 + 模块内纪律一致性缺口**，按票面修正后的方向修复。

## 变更

- `src/embodied_agent/speech/eai_bridge.py`：playback_end 分支 `proc = self.player.finish()` → `proc = await asyncio.to_thread(self.player.finish)`。`finish()` 保持同步签名（返回 Popen），写盘 + Popen 整体移出事件循环；对外接口与事件契约（seq 回显、Timer 清理）不变。
- `src/embodied_agent/speech/pc/pc_service.py`：`__file__:` 分支改 `await asyncio.get_running_loop().run_in_executor(None, self._load_wav_file, ...)`，与 synthesize 分支对称；`_load_wav_file` 保持同步签名。
- 同步 `deploy/linux/bridge_dist/eai_bridge.py`、`deploy/linux/speech_dist/pc_service.py`（铺平副本同 PR 同步纪律）。

## 测试结果

- `tests/embodied_agent/speech/test_eai_bridge.py` 新增 `test_playback_end_finish_runs_off_event_loop`：走公开 `run()` seam（WS/采集/子进程/日志推送全为 I/O 边界 fake），断言 `Popen`（finish 尾部）在无 running loop 的 worker 线程执行——修复前会落在事件循环线程。
- `tests/embodied_agent/speech/test_pc_service_http.py` 新增 `test_file_tts_reads_wav_off_event_loop`：HTTP POST /v1/tts 带 `__file__:` 前缀，断言 `wave.open` 在 worker 线程执行。
- `uv run ruff format` + `uv run ruff check src/ tests/`：全部通过。
- `uv run pytest tests/embodied_agent/speech -v`：107 passed, 16 skipped（模型文件类环境在线性跳过），0 failed。

## 遗留

- 无。盒端 `speech_dist` 副本已有 `test_prebuilt_asset_resolves_pc_windows_path_in_box_assets` 覆盖 `__file__:` 功能路径（修复后经 run_in_executor 仍通过），未额外加盒端线程上下文断言。
