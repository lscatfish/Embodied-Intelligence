# 2026-09-01 issue #1116：test_speech_parallel 等状态就绪收敛共享 wait_until

## 背景与判定

扫描存疑票 #1116（tests/embodied_agent/agent/test_speech_parallel.py）。独立复查结论与 git 历史核对一致：

- **属实（低严重度）**：`_wait_commands`/`_wait_spoken` 手搓轮询（0.01s 步进 + `asyncio.wait_for` 限时、超时抛裸 `TimeoutError`）与共享 `wait_until` fixture 并存，违反核心纪律 5「等状态就绪一律 wait_until」与「同一功能禁止重复实现」。这两个函数由 #189（85bd272a）、#340（9728b935，2026-08-12）引入，早于 `wait_until`（#363，2026-08-14 合入）——属共享基建出现前的手搓轮询未迁移，此前并未修复过。
- **误引不修**：票面「全流程用例以 move_delay=0.3 跑超 5s」系误引——move_delay 属同文件 `test_stop_clears_queue_and_interrupts_inflight`；`test_mapping_and_first_pick_run_while_opening_inflight` 无 move_delay，实测 ~4.05s 未超 5s 单测目标，外层 `wait_for(run_task, timeout=10)` 余量充足。此条不改。

## 变更

纯测试重构，不碰生产代码：

- 删自造轮询 `_wait_commands`/`_wait_spoken`（两个顶层函数）。
- 4 个用例注入 `wait_until` fixture，9 处调用点改 `await wait_until(lambda: <条件>, timeout=5)`：语义等价（同为 0.01s 轮询），超时消息升级为「wait_until 超时：Xs 内条件未满足」，失败时能定位卡在哪个条件。
- 保持 `asyncio.wait_for(run_task, timeout=10)` 不动（那是给整条任务跑完的兜底，非等状态就绪）。

## 测试

- `uv run ruff check` / `ruff format --check`：通过。
- `uv run pytest tests/embodied_agent/agent/test_speech_parallel.py -v`：4 passed（迁移前后一致）。

## 遗留

- 若后续担心 `test_mapping_and_first_pick_run_while_opening_inflight` 贴近 5s 单测边界，可审视 vision detect / evidence 写盘耗时构成，但属独立优化，非本票主项（复查亦如此结论）。
