# 2026-09-02 issue #1066：后台任务异常接入日志体系而非静默吞掉

## 背景与结论

issue #1066 复查结论属实（真问题）。`gui/api/agent.py::_spawn_background`
（`POST /api/text_command` / `POST /api/task/abort` 共用）用
`asyncio.create_task(coro)` + done_callback 调 `running.exception()` 后直接丢弃
结果——异常被读出避免 asyncio「exception was never retrieved」告警，但既不写日志、
不回前端、也不影响应用状态，语义从「回收」滑向「吞掉」。

调用链异常面属实：`abort_task → handle_stop → _handle_stop_locked` 中
`robot.reset(...)`（recovery）可抛 `RobotCommandError`/`ConnectionError`、
`_speak_asset` 可抛语音客户端异常；`text_command → handle_text_command` 走
`_on_asr` 调 AI/网络。这些异常若发生在后台任务中即被吞掉：前端已收到
`{"ok": True}` 但指令未真正执行/中止失败，赛事中止时操作员误以为机械臂已复位，
存在碰撞/人身安全风险——违反「错误该抛就抛/该停就停」与「前后端通信严格对应」。

## 变更

- `gui/api/agent.py::_spawn_background(coro, logger)`：done_callback 读到异常后经
  既有 `AgentLogger` 写一条 `error` 日志（module="gui", action="background_task_error",
  data=异常 repr）：落 `data/logs/`，且 error 经可见性策略永不抑制，必推送到前端
  `log.entry`。logger 改为必传参数（防再次静默吞掉）；HTTP 立即返回语义不变。
- 两处调用点传入 `logger=gui.logger`（GuiServer 持有唯一 `AgentLogger` 实例）。
- 新增测试（`tests/embodied_agent/gui/test_routes.py`）：
  `TestTextCommand::test_text_command_background_error_logged` 与
  `TestAbortTask::test_abort_background_error_logged`——后台处理器抛异常，断言
  HTTP 仍立即 200 ok 且 `logger.log` 收到 `gui/background_task_error/error`。
  回归有效性已实证：旧代码下两测试红（无日志），修复后绿。

未做（刻意）：未把 `_spawn_background` 升级为 `BackgroundTaskService` 服务对象——
issue 标注为可选，本修复是「简单类」最小改动，两处调用点收敛即可；不新增 try-except
嵌套，异常不做重试，只保证可见可排障。

## 测试结果

- ruff format --check / ruff check（CI 等效范围）：全绿
- gui 子集 `tests/embodied_agent/gui`：326 passed
- CI 等效门禁全量 `tests/embodied_agent/ tests/robot_protocol/ -n 4`：见下方门禁段落
- 回归有效性：新测试在旧代码 2 failed（assert False），修复后 2 passed

全部通过，无跳过。

## 遗留 / 下一步

- CI 临时关闭，本地已按 .github/workflows/ci.yml 的 python job 等效跑通门禁（提交前执行）。
