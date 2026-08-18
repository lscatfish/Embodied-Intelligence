# 2026-08-18 修复 test_loop_watchdog CI 抖动（心跳断言改为轮询等待）

## 背景

PR #496（release v0.8.0 → main）的 CI 运行 32096162476 失败，唯一失败点：
`tests/speech/test_loop_watchdog.py::test_heartbeat_logs_when_healthy`，断言
`assert any("pc hb alive" in m for m in messages)` 得 False——看门狗在 0.2s 观察
窗口内一条心跳日志都没产生。业务代码无回归（同一批改动在 sim 分支全量运行通过，
本地也复现不出），属 CI 高负载下的时序抖动。

## 根因

CI python job 用 `uv run pytest tests/ -n 4` 在共享 Windows runner 上并行跑整库。
测试原先固定 `await asyncio.sleep(0.2)` 后断言心跳：事件循环一旦被并行重活挤占，
看门狗首轮 `await asyncio.sleep(0.05)` 还没被调度到，测试自己的 sleep 先醒来就把
任务 cancel，一条心跳都没有；且看门狗 `lag > 1.0` 时只记 warning（event loop lag）
不记 `pc hb alive`，进一步放大误报面。

## 修改文件

- `tests/speech/test_loop_watchdog.py`（仅测试，不动业务代码）

## 功能点

- 把固定睡 0.2s 改为轮询等待心跳出现（每 10ms 查一次 `messages`，5s 超时）；
- 心跳一旦出现即通过，正常路径 ~0.05s 返回，远低于单测 <5s 目标；
- 5s 内仍无心跳才按真失败断言（保持原断言敏感度，未放宽到接受 warning）。

## 测试结果

- `uv run pytest tests/speech/test_loop_watchdog.py -n 4` 连跑 5 次：2 passed 全绿；
- `uv run pytest tests/speech/ -n 4`：112 passed, 2 skipped，无回归。

## 遗留 / 下一步

- 修复已合入 building 本地工作区，PR #496 重跑 CI 应转绿（待 GitHub 端验证）。
