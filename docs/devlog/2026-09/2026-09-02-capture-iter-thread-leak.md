# 2026-09-02 speech/audio_io.py：capture_iter 超时泄漏线程与恢复期吞块修复（#1055）

## 问题核实（独立实证，非仅采信票面）

在 Python 3.13.7 本机用真实 `CaptureAudioIO` 类（伪造 sounddevice.InputStream，仅伪造 I/O）复现，三项指控全部成立：

1. **线程泄漏**：队列空窗 0.6s（3 个 0.2s 轮询周期）内 `threading.active_count()` 1 → 4——`wait_for` 超时取消的只是 asyncio 包装 future，RUNNING 中的 concurrent future 取消不掉（`Future.cancel()` 返回 False），每轮超时遗留一个阻塞在 `Queue.get` 的孤儿线程。
2. **恢复期吞块**：空窗后投喂 A/B/C 三块，消费方只收到 `['C']`——A/B 被孤儿 get 逐个吃掉，结果因 asyncio 侧已取消被 `_chain_future` 静默丢弃。
3. **退出挂起**：`asyncio.run` 的 `shutdown_default_executor` 与解释器 atexit join 等待泄漏线程，进程退出挂死（复现脚本被 timeout 击杀，exit_code=124）；xdist 下表现为 worker "Not properly terminated"。

## 改动

- `capture_iter` 等待机制：`wait_for(run_in_executor(None, q.get), 0.2)` 改为 `run_in_executor(None, partial(q.get, timeout=0.2))`——阻塞等待由 `Queue.get` 自限时，超时抛 `Empty` 即归还线程。空窗零泄漏、恢复零吞块、退出零挂起，stop 响应性（≤0.2s）与取块时延语义不变。未采用「单在途 get 复用 + stop 哨兵」方案：需引入哨兵协议且生成器被遗弃（不调 stop）时仍遗留阻塞线程；自限时 get 在一切遗弃路径下 ≤0.2s 自愈，改动最小。
- 收敛重复实现：`AudioIO` 改为继承 `CaptureAudioIO`（采集面含修复后的 `capture_iter`/`_capture_callback` 单点实现），只保留播放面（play/playback_callback/play_queue_size/clear_playback/output stream）。对外类名、构造签名、方法语义全部不变。
- 部署包同步：`deploy/linux/bridge_dist/audio_io.py`、`deploy/linux/speech_dist/audio_io.py` 与 src 三副本字节一致（speech/AGENTS.md 同步纪律）。

## 测试

`tests/embodied_agent/speech/test_audio_io.py` 新增 4 用例（伪造 sounddevice 仅 I/O 边界，断言走公开接口）：

- `test_capture_iter_keeps_all_blocks_after_idle_window`：空窗 0.6s 后投 A/B/C，全部到达（修复前红：只收到 C）。
- `test_capture_iter_recovers_after_repeated_idle_polls`：连续 4 轮空窗 + 单块投喂全部恢复（修复前红：全部被吞）。
- `test_capture_iter_exits_promptly_after_stop`：stop 响应性契约锁（修复前后均绿，防回归）。
- `test_audio_io_capture_delivers_fed_blocks`：收敛后 AudioIO 经继承复用采集实现的接线锁。

修复前红跑另实证：旧代码下 xdist worker 跑过 capture_iter 测试后进程退出挂死（node down），修复后无此现象。

## 测试结果

- `uv run ruff format --check`（src/embodied_agent、src/robot_protocol、tests/embodied_agent、tests/robot_protocol、tests/conftest.py）：377 files 全绿
- `uv run ruff check`（同范围）：通过
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1784 passed, 17 skipped（跳过均为环境守卫用例）

## 遗留

- 无。盒端模式同池拖累（KWS/ASR/TTS 与泄漏 get 共用默认线程池）随泄漏消除一并解除，未单独改动。
