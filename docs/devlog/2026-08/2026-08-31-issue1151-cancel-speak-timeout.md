# 2026-08-31 修复 cancel_speak 未捕获 ReadTimeout 拖垮停止/复位事务（#1151）

## 问题

`SpeechClient.cancel_speak` 仅捕获 `httpx.ConnectError`。PC 语音服务事件循环冻结
（TCP 仍 accept 但无响应，`pc_service.py` `_loop_watchdog` 注释记录的历史真实事故模式）
时，POST `/v1/tts/cancel` 以 `httpx.ReadTimeout` 超时逃逸，沿
`Announcer.cancel()` → 编排器 `_handle_stop_locked` / `handle_reset` 传播，
跳过 `robot.reset` 与状态回 IDLE；GUI 路径再被 `_spawn_background` 静默吞掉，
赛场表现为「点了停止但状态仍 EXECUTING、机械臂未复位、日志无痕迹」。

## 修复

- `speech/client/client.py` `cancel_speak`：异常捕获扩为
  `(httpx.ConnectError, httpx.TimeoutException)`，与同文件 `_post_tts` 口径对齐
  （语音为可选模块，失败不抛、只告警）；失败分支置位 `tts_event`——与
  `tts.cancelled` 事件「取消总解开等待」同语义，让卡在 `wait_for_tts_done`
  （30s 超时）的消费协程立即放行，停止事务不被拖长（否则收口播报 `wait_idle`
  跟着卡，状态回 IDLE 最长延迟约 40s）。
- `agent/AGENTS.md`：`_event_lock`「不得跨播报持有」句补例外——停止/复位事务
  自身的打断与收口播报在锁内完成（消除与 `docs/design/07-agent.md` 停止路径
  的字面歧义，issue 附带建议）。

## 测试

- 新增 `test_speech_client.py`：`cancel_speak` 遇 `ReadTimeout`（冻结场景）/
  `ConnectError` 均不抛异常且置位 `tts_event`。
- 回归：`tests/embodied_agent/speech/` 全目录 + `agent/test_speech_parallel.py`
  共 106 passed / 16 skipped（模型文件环境性跳过），ruff check/format 通过。

## 遗留

- `_spawn_background` 吞后台任务异常无日志：#1066 正主，独立票处理，本 PR 不混入。
- `cancel_speak` 的 `timeout=10.0` 未动（无证据的调参超出票面；冻结场景吃满 10s
  只延迟复位动作、不再中断事务）。
