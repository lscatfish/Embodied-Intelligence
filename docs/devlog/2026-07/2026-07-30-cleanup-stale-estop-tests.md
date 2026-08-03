# 清理废弃急停（STOP）残留测试

> 分支：`feat/arm-debug-console`（并入 PR #84）。急停功能此前已从代码删除，但相关测试未同步，导致 4 个既有失败。

## 背景

急停（`STOP` 命令 / `robot.stop()`）功能已从生产代码删除：`RobotClient`/`RobotService` 无 `stop` 方法，`RobotService.reset()` 只做 `释放 -> 关灯 -> 回原点`（不发 STOP）。但 4 个测试仍按旧契约断言 STOP，长期红：

- `tests/agent/test_agent_flow.py`：3 个用例 `assert "STOP" in robot.commands`（`test_stop_cancels_running_task`、`test_reset_intent_full_flow`、`test_reset_during_execution`）。
- `tests/agent/test_aubo_smoke_server_v2.py::TestSpeedAndStop::test_stop`：发 `STOP` 期望 `OK`，但冒烟模拟器 `_ALL_COMMANDS` 从未含 STOP，返回 `ERROR,UNKNOWN_CMD,STOP`。

> 注：此前一度尝试在 `RobotClient`/`RobotService`/冒烟服务器**重新加回** STOP 来"修复"，方向错误--急停是已删除功能，正确做法是清理过时测试，不复活功能。已回退该尝试。

## 修改文件

| 文件 | 改动 |
|------|------|
| `tests/agent/test_agent_flow.py` | 删除 3 处 `assert "STOP" in robot.commands`（及 `# 复位发了急停` 注释）；删除 `MockRobotClient.stop`（急停 mock，已无调用方）。停止意图相关断言（`handle_stop`、`stopped.wav`、fuzzy "停止"）保留。 |
| `tests/agent/test_aubo_smoke_server_v2.py` | 删除 `TestSpeedAndStop::test_stop`（纯测急停命令）。 |

不动任何生产代码（`src/`、`tools/`）。

## 测试结果

- `uv run pytest tests/`：**602 passed, 8 skipped, 0 failed**。
- 4 个既有失败全部消除；ruff check/format 通过。

## 遗留

- 无。`TestSpeedAndStop` 类现仅含 `test_speed`（类名沿用，未改名，非阻塞）。
- 真机 Lua 脚本仍保留 `STOP`（`robot_fast_stop`）实现，属底层能力；PC 侧不再调用，本次不动。
