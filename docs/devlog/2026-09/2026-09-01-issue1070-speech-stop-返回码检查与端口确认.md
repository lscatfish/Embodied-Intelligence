# issue1070：LocalSpeechServiceManager.stop() 误报成功修复

## 背景

全仓静态扫描分块 S10b-gui-ops 提出：`gui/ops/speech/service.py` 的 `stop()` / `_kill_by_port()`
两处失败路径都报成功。owner 复查结论为真问题（2026-08-30 评论），issue 关联 #237（双活互斥）。

## 历史追溯

- `8c4704b2`（07-24）引入语音服务 start/stop/status；
- `a81ce2ea`（07-25）stop 改为按端口反查 PID 杀进程树；
- `43855a22`（07-29）stop 轮询等待端口释放，修复"连续 stop+start 重启失败"——但只解决
  "taskkill 返回 ≠ 端口已释放"，未处理"端口最终没释放"的失败收口；
- `e52b0bec`（08-22，issue #711）netstat 解码 errors="replace"。

## 根因（两处）

1. `_kill_by_port()`：`subprocess.run(["taskkill", ...])` 的 returncode 完全不检查，只要
   找到 PID 就返回 `(True, ...)`。权限不足 / PID 已失效 / 进程受保护时杀失败仍被当成功。
2. `stop()`：`killed=True` 分支轮询 5s 后无条件返回 `ok=True`，即使端口始终未释放，
   也报"语音服务已停止"——与"保证 stop 返回后可安全重启"的设计初衷矛盾。

## 修复内容

`src/embodied_agent/gui/ops/speech/service.py`：

- `_kill_by_port()`：检查 `result.returncode`，非零返回 `(False, "终止命令返回非零（rc，PID n）")`，
  保留原异常捕获语义。
- `stop()`：`killed=True` 分支用 `released` 标志确认端口真正释放；20 次轮询（5s）耗尽仍未释放
  返回 `{"ok": False, "msg": "端口 <port> 仍被占用，停止失败"}`。返回字段 `ok/msg` 不变，
  前端契约零变化。

`location.py` 无需功能改动：`_switch_to_box` 早已按 `stop().get("ok")` 拼接"本地服务停止失败"
后缀，修复后该失败路径（原恒 ok=True 不可达）真正生效；"停失败无害"注释依旧准确
（切换事务不因停失败而失败，仅提示手动停止）。

## 测试

`tests/embodied_agent/speech/test_speech_service_manager.py` 新增 3 个用例（红绿验证通过，
旧代码下全部变红）：

- `test_stop_reports_failure_when_kill_command_fails`：returncode 非零 → ok=False，不进入轮询；
- `test_stop_reports_failure_when_port_stays_occupied`：kill 成功但 5s 端口未释放 → ok=False，
  断言 sleep 20 次耗尽；
- `test_stop_ok_when_port_released`：正常路径回归（ok=True + PID 详情 + 提前结束轮询）。

## 测试结果

- `uv run ruff check` / `ruff format`：通过，无改动。
- `tests/embodied_agent/speech/`：105 passed, 16 skipped。
- `tests/embodied_agent/gui/test_speech_location_switch.py`：15 passed（切换事务语义未破坏）。

## 遗留

无。PR 合入后关闭 issue #1070。
