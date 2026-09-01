# 2026-09-02 bridge chunk gap 计时口径修复（issue #1059）

## 核实结论

issue #1059（building 侧扫描存疑票，票面经复查修正三处表述）**属实**：`on_bridge_pcm` 的
gap 计时锚点取的是「本包**开始处理**时刻」而非「chunk **到达**时刻」，PC 自身 ASR
decode/unload 阻塞被算进 gap 并误归因为盒子/网络卡顿。

- 涉事函数 `SpeechPipeline.on_bridge_pcm`（`src/embodied_agent/speech/pc/pc_service.py`）：
  `now = self._monotonic()` 在本块处理起点打点，与上一块处理起点求差即 gap。
- 唯一生产调用方是 `audio_bridge` WS 接收循环的串行 `await on_bridge_pcm`：decode（`run_in_executor`
  但仍在接收链上）、unload、publish 期间接收循环阻塞，WS 缓冲里到达的帧排队；下一帧开始
  处理时 `now` 已被推迟 ≈ 上一帧的 PC 处理耗时，gap = decode+unload+publish 量级，告警措辞
  「连接内卡顿，排查盒子侧/网络」指向错误环节。
- 实证形态（同型盒端部署包 `deploy/linux/speech_dist/pc_service.py`，#237 真机日志）：
  gap ≈ 解码耗时，时间戳与 `ASR result` 逐条同毫秒——0.64s 音频解码 5.81s → gap 5.81s。
- 修正点（与票面复查一致）：默认 `asr_idle_unload_s=0.0`（unload 直通，不在阻塞链上）；
  原票「receive 返回后立即打点」不可行（接收循环被阻塞时到达时刻同样被推迟，需改并发消费
  队列，超最小改动边界）；gap 按处理时点计时曾为 304s 事故取证立功，问题定性为**归因措辞
  误导**而非「不该计入 PC 耗时」。

## 变更

- `src/embodied_agent/speech/pc/pc_service.py` + `deploy/linux/speech_dist/pc_service.py`（铺平副本同步）：
  - `on_bridge_pcm` speech_end 分支 decode/unload/publish 完成后 `_last_chunk_ts = 0.0`
    （复用「首包重置基准」语义），下一包重建基准、不继承 PC 处理时长；其余路径 gap 探测面不变
    （304s 事故的 gap 旁证保留）。
  - decode 前后取耗时（用注入时钟 `self._monotonic()`，盒端 `time.monotonic()`），>0.5s 打
    `ASR decode took X.XXs` 告警（PC 侧/本机解码耗时），把「PC 自身慢」的取证信号从错位
    gap 搬回显式归因位。
  - `last_chunk_ts` 只读快照 docstring 校正语义（0 表示未建立基准：连接首包前 / speech_end 处理后）。
- 不改既有方法对外签名与语义；默认 unload 直通路径无行为变化。

## 测试结果

- `tests/embodied_agent/speech/test_gap_attribution.py` 新增 2 条（#790 时钟注入形态）：
  - `test_no_gap_after_speech_end_processing`：decode 拨时钟 +5s 模拟自身阻塞，断言处理后
    基准重置（`last_chunk_ts == 0`）且下一包不报 gap（修复前失败：gap 5s 误报）。
  - `test_slow_asr_decode_logged_with_pc_attribution`：慢解码显式打 ASR decode 耗时告警。
- `uv run pytest tests/embodied_agent/speech/ -n 4`：114 passed, 12 skipped, 0 failed。
- CI 等效门禁（`ruff format --check` / `ruff check`）：全部通过。
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：除预存在 flaky 用例
  `tests/embodied_agent/vision/vm/test_vm_client.py::TestCapture::test_capture_returns_new_image`
  （2s 超时 socket 在并行负载下偶发超时；单跑与去本改动重跑均通过、该文件单独 -n 4 跑 1/3 失败）
  外全部通过，与本次改动无关。

## 遗留

- 盒端 `speech_dist` 已随铺平副本同步；下次 `remote_deploy.py deploy` 一并下发。
- flaky 用例 `test_capture_returns_new_image`（并行负载下 2s 超时竞态）另开 issue 跟踪。
