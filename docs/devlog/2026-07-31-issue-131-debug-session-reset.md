# 颜色识别调试会话 ready 态复位（issue #131）

> 任务二颜色识别调试会话执行过一步后停在 ready 态（步间等待）时无任何出口：create 被 409 拒绝、页面中止按钮够不到步间空闲的会话。新增 `POST /api/color-recognition/session/reset` 复位入口，前端 ready 态显示「复位会话」按钮，「中止会话」按钮收口为仅 running 态显示。

## 问题现象

在 `/color-recognition` 页面创建调试会话并执行过一次「下一步」后，会话停在 `ready` 态（步间等待）。此时用户想放弃半成品会话重来，发现：

- 再次创建会话被 `409 session_active` 拒绝（已有活动会话）；
- 页面「中止会话」按钮调 `POST /api/task/abort`，但步间等待时 Agent 已回 IDLE、没有正在跑的任务，中止不到会话本身。

会话被永久卡在 ready 态，除非重启进程（内存态会话不持久化）。

## 根因

会话状态机缺少 ready 态的出口：既有取消路径（`ColorRecognitionDebugTask.start` 捕获 `CancelledError` 后调 `session.cancel()`）只能由任务中止触发，而 ready 态没有任务在跑，`/task/abort` 无从生效；`create` 又拒绝在 ready/running 态重建。ready 态事实上是死锁态。

## 修复

- **后端复位链路**：新增 `POST /api/color-recognition/session/reset`（`src/embodied_agent/gui/routes.py`）→ `AgentOrchestrator.reset_color_recognition_debug_session()`（`_event_lock` + IDLE 守卫，与 create/run_next 同款，忙时抛 `task_busy`）→ `ColorRecognitionDebugSession.reset()`：仅 ready 态可用，内部复用 `cancel()`——当前步标记 cancelled、存证据到 `data/evidence/`、状态转 `cancelled`；非 ready 态抛 `DebugSessionError("session_not_ready")`，路由返回 409。running 态须先用既有中止按钮（任务取消路径会调 `cancel()` 使会话变 cancelled），reset 拒绝以免与在跑步骤竞争。
- **前端按钮分工**（`ColorRecognitionView.vue`）：ready 态显示「复位会话」按钮（调 reset 接口）；原「中止会话」按钮从 ready+running 改为仅 running 显示——ready 态它本来就够不到会话，属于误导性按钮。复位/中止后会话变 cancelled，`canCreate` 覆盖 cancelled，创建区自动回归可重新创建。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/agent/tasks/color_recognition_debug.py` | 新增 `reset()`：仅 ready 态可用，复用 `cancel()` 存证据并转 cancelled；非 ready 抛 `DebugSessionError("session_not_ready")`。 |
| `src/embodied_agent/agent/orchestrator.py` | 新增 `reset_color_recognition_debug_session()`：`_event_lock` + IDLE/`_intent_busy`/`_debug_precheck_busy` 守卫，复位后返回会话快照。 |
| `src/embodied_agent/gui/routes.py` | 新增 `POST /api/color-recognition/session/reset`；Agent 未启动返回 503，`DebugSessionError` 返回 409。 |
| `src/embodied_agent/gui/frontend/src/api.js` | 新增 `resetColorRecognitionSession()` 端点封装。 |
| `src/embodied_agent/gui/frontend/src/views/ColorRecognitionView.vue` | ready 态新增「复位会话」按钮与 `resetSession()` 方法；「中止会话」按钮改为仅 running 态显示。 |
| `tests/agent/test_agent_flow.py` | 新增 `test_color_recognition_debug_session_reset_from_ready`。 |
| `tests/gui/test_color_recognition_routes.py` | 新增 `test_color_recognition_session_reset`。 |
| `docs/design/08-gui.md` | REST API 表补 reset 行；颜色识别实验页小节补复位入口与「中止仅 running」语义。 |
| `docs/design/07-agent.md` | 调试会话小节补 `reset()` 生命周期出口说明。 |
| `docs/devlog/2026-07-31-issue-131-debug-session-reset.md` | 本文档。 |

## 测试结果

- `tests/agent/test_agent_flow.py::test_color_recognition_debug_session_reset_from_ready`：通过（ready 态 reset 成功转 cancelled 并可重建；非 ready 态 reset 抛 `session_not_ready`）。
- `tests/gui/test_color_recognition_routes.py::test_color_recognition_session_reset`：通过（路由层 409/503 语义与快照返回）。

## 遗留

- 无。
