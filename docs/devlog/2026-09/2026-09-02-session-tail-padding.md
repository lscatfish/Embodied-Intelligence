# 2026-09-02 speech session 尾窗补零进入 VAD/ASR 缓冲修复（issue #1054）

## 新增/变更的功能点

- 问题：`RealtimeSession.push_chunk` 移植自 MiniMind-O，上游发送端恒发 4096（4×1024）整块使补零分支永不触发；本项目 EAI_BOX 按 100ms/1600 样本（`bridge_chunk_ms=100`）整块直喂，1600 = 1024 + 576，尾窗 576 样本被 `np.pad` 补 448 零成 1024 后照常进 VAD 与 ASR 缓冲：
  - 每 100ms 块注入 448 个零样本（占真实样本 28%，占缓冲内容约 21.9%），ASR 输入出现周期性 28ms 零洞；
  - `speech_samples`/`silence_samples` 按 2048/100ms 虚计（1.28×），`vad_min_silence_ms=800` 实际约 700ms 即判停，话尾易截断；
  - 尾窗 VAD 概率被零稀释，句尾音素判定降权。
- 修复（`src/embodied_agent/speech/pc/session.py`）：`push_chunk` 改为跨 chunk 残差凑窗——残差与 chunk 拼接后仅按 `window_size` 切满窗，不足一窗的尾段存入 `self.residual`（有界 <1024 样本）留待下一块，删除 `np.pad` 补零路径；`reset()` 一并清残差；`interrupt`/`speech_end` 提前返回时丢弃残差，对齐原实现"循环中断后剩余样本不处理"的语义。公开签名 `push_chunk(chunk, window_size=1024)` 与四种返回值、`ring` 预滚动、`speech_end` 尾静音删除逻辑均不变。
- 部署包同步（speech/AGENTS.md 纪律）：`deploy/linux/speech_dist/session.py` 同 PR 同步（仅 import 行差异）。

## 测试结果

- 新增回归测试（`tests/embodied_agent/speech/test_session.py`，先证伪后修复）：
  - `test_session_asr_buffer_free_of_padding_zeros`：5×1600 块喂入后 `get_audio()` 长度恰为满窗样本数（7168）且全非零（修复前 10240 且含 2240 个零，红）；
  - `test_session_vad_windows_match_input_stream`：喂 VAD 的窗口序列与输入流逐样本对齐（修复前含补零洞，红）；
  - `test_session_silence_stop_matches_min_silence_ms`：触发 `speech_end` 所需静音块数 ≥ `min_silence_ms` 换算块数（修复前 800ms 配置第 7 块即停，红）；
  - `test_session_reset_clears_state` 补 `reset()` 清残差断言。
- 门禁（CI 等效，worktree 本地）：`ruff format --check` 377 files already formatted；`ruff check` All checks passed；`pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` → 1831 passed / 17 skipped（首轮 vision/vm/test_vm_client 1 例并发 flaky，单独重跑与全量复跑均通过，与本次 speech 改动无关）。
- speech 目录全量：128 passed / 12 skipped。

## 遗留问题或下一步计划

- 修复后判停粒度受窗口量化影响（64ms/窗），`vad_min_silence_ms` 实际生效时长在配置值 +0~64ms 内，属正常量化偏差。
- 首轮门禁中 `tests/embodied_agent/vision/vm/test_vm_client.py::TestCapture::test_capture_returns_new_image` 出现一次并发偶发失败，值得另开 issue 跟踪（本 PR 未处理）。
