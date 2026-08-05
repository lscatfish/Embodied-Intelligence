# 2026-08-05 issue #237 bug 2：盒子端回声抑制漂移修复

## 背景

issue #237 的 5 个现象中，PR #252 已修 bug 1（前端选项卡回退）与 bug 5（两语音服务互斥），但 **bug 2（远程 ASR 解码乱码）** 当时标注"待盒子上线验证"，issue 仍 OPEN。本次从代码层面定位并修复。

## 根因（日志 × 代码双向收敛）

盒子端 eai_box 日志反复出现两类乱码：

```
ASR result: 'acia'
ASR result: 'acia\n， 2000\n年， 2000\n年， ...'
ASR result: 'acia\n\n\n，<br>\n<sup>1</sup>，<br>\n<sup>2</sup>，...'
```

关键时间线：**TTS 播放结束（`Playback done seq=5`）后 0 秒内 VAD 立即报 `speech start`**，随后 ASR 解码出含 HTML 标签（`<br>`/`<sup>`）与换行符的内容——这是"喇叭刚播放的 TTS 被麦克风回采集、VAD 误判为命令、ASR 把回声解码"的典型特征。

对比 `src/embodied_agent/speech/pc_service.py` 与 `deploy/linux/speech_dist/pc_service.py` 的 `SpeechPipeline`，发现**回声抑制逻辑漂移**：

- **PC 端（src）** `on_playback_done`：
  ```python
  self.bridge.on_playback_done(seq)
  if seq is not None:
      self._vad_suppress_until = max(self._vad_suppress_until, time.monotonic() + 0.4)
  ```
  播放完成时追加 0.4s 抑制，兜底回声尾音。

- **盒子端（speech_dist）** `on_playback_done` 只记账、**不追加抑制**；且 `_do_agent_tts`/`_play_wakeup_reply` 的抑制窗口按"预期播放时长"提前计算（`now + duration_s + 0.4`），实际播放完成时间因 aplay 启动/调度延迟可能更晚，导致**播放结束瞬间窗口已过期**，喇叭回声漏进 VAD，被 ASR 解码成乱码。

## 修复

`deploy/linux/speech_dist/pc_service.py` 与 `src/embodied_agent/speech/pc_service.py` 同步（播放完成后用 `max` 单调追加抑制窗口）：

1. `_do_agent_tts`：`wait_playback_done` 成功后追加 `_vad_suppress_until = max(_vad_suppress_until, time.monotonic() + 0.4)`。
2. `_play_wakeup_reply`（盒子端）：等待应答真实播完再追加抑制窗口；src 端已由 bridge 回执经 `on_playback_done` 覆盖，保持等价。
3. `on_playback_done`（盒子端）：补上与 src 端一致的追加逻辑。

## 测试

- 新增回归测试 `tests/speech/test_box_speech_pipeline.py`：
  - `test_tts_playback_done_extends_vad_suppress`：TTS 真实播完后 `_vad_suppress_until` 延长到未来。
  - `test_wakeup_reply_playback_done_extends_vad_suppress`：唤醒应答播完后同样延长。
- `uv run pytest tests/speech/`：**83 passed, 2 skipped**。
- `ruff check` / `ruff format --check` 通过。

## 遗留

- 回声抑制兜底解决"播放回声污染 VAD"这一确定性路径；若真机上 aarch64 int8 ASR 对干净语音仍乱码，需用 PR #252 的 `AUBO_SPEECH_DEBUG_DUMP_DIR` 转储复现段，回 PC 用 `Qwen3ASR.recognize` 解码对照，定位运行时差异。
- 修复需重新部署 `speech_dist` 包后生效。