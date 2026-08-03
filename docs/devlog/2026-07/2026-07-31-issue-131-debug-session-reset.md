# 颜色识别调试会话 ready 态复位（issue #131）

> 任务二颜色识别调试会话执行过一步后停在 ready 态（步间等待）时，既有「中止会话」重出口会停任务并做机器人复位，但用户只想轻量放弃半成品会话并重新创建。新增 `POST /api/color-recognition/session/reset` 作为 ready 态的轻量专用出口：复位等同删除会话（先 `cancel()` 存证据，再清空 `_steps`/`_current_index`/`_precheck`/`_error`，状态回 `inactive`），前端旧会话面板随之消失，可直接重新 create。ready 态仍保留「中止会话」按钮作重兜底。

## 问题现象

在 `/color-recognition` 页面创建调试会话并执行过一次「下一步」后，会话停在 `ready` 态（步间等待）。此时用户想放弃半成品会话重来，发现：

- 再次创建会话被 `409 session_active` 拒绝（已有活动会话）；
- 页面「中止会话」按钮调 `POST /api/task/abort` 可达，但它是重出口：会取消任务并调用机器人复位，且中止/取消后旧会话快照仍保留在页面上，用户仍然"没法删除创建的那一个对话"。

因此需要一个 ready 态的轻量专用出口，直接让旧会话消失并可重新创建。

## 根因

会话状态机缺少 ready 态的轻量出口：既有中止路径（`GuiServer.handle_stop()` → `AgentOrchestrator._handle_stop_locked()`）在 READY 态会调 `session.cancel()`，但它同时停止当前任务并重置机器人，且取消后旧会话快照仍保留在页面；`create` 又拒绝在 ready/running 态重建。用户需要一个只删除会话、不影响任务与机器人的轻量出口。

## 修复

- **后端复位链路**：新增 `POST /api/color-recognition/session/reset`（`src/embodied_agent/gui/routes.py`）→ `AgentOrchestrator.reset_color_recognition_debug_session()`（`_event_lock` + IDLE 守卫，与 create/run_next 同款，忙时抛 `task_busy`）→ `ColorRecognitionDebugSession.reset()`：仅 ready 态可用，内部先 `cancel()`——当前步标记 cancelled、存证据到 `data/evidence/`；随后清空 `_steps`/`_current_index`/`_precheck`/`_error`，状态回 `inactive`。这等同于删除会话，前端旧会话面板（v-if 按 steps/precheck 非空渲染）随之消失，创建区直接可重新 create。非 ready 态抛 `DebugSessionError("session_not_ready")`，路由返回 409。running 态须先用既有中止按钮。
- **前端按钮分工**（`ColorRecognitionView.vue`）：ready 态显示「复位会话」按钮（调 reset 接口）作为轻量主出口；「中止会话」按钮保持 ready+running 显示作重兜底，当 reset 遇 `task_busy` 409 时用户仍有出口。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/agent/tasks/color_recognition_debug.py` | 新增 `reset()`：仅 ready 态可用，先 `cancel()` 存证据，再清空会话数据使状态回 `inactive`；非 ready 抛 `DebugSessionError("session_not_ready")`。 |
| `src/embodied_agent/agent/orchestrator.py` | 新增 `reset_color_recognition_debug_session()`：`_event_lock` + IDLE/`_intent_busy`/`_debug_precheck_busy` 守卫，复位后返回会话快照。 |
| `src/embodied_agent/gui/routes.py` | 新增 `POST /api/color-recognition/session/reset`；Agent 未启动返回 503，`DebugSessionError` 返回 409。 |
| `src/embodied_agent/gui/frontend/src/api.js` | 新增 `resetColorRecognitionSession()` 端点封装。 |
| `src/embodied_agent/gui/frontend/src/views/ColorRecognitionView.vue` | ready 态新增「复位会话」按钮与 `resetSession()` 方法；「中止会话」按钮保持 ready+running 显示作重兜底。 |
| `tests/agent/test_agent_flow.py` | 新增 `test_color_recognition_debug_session_reset_from_ready`：断言复位后 snapshot `state == "inactive"`、`steps == []`、`precheck == []`、`error is None`，且可重新 create。 |
| `tests/gui/test_color_recognition_routes.py` | 新增 `test_color_recognition_session_reset`：断言路由返回 `state == "inactive"`、不可复位时 409。 |
| `docs/design/08-gui.md` | REST API 表补 reset 行；颜色识别实验页小节补复位入口与「ready 态保留中止作重兜底」语义。 |
| `docs/design/07-agent.md` | 调试会话小节补 `reset()` 生命周期出口说明。 |
| `docs/devlog/2026-07/2026-07-31-issue-131-debug-session-reset.md` | 本文档。 |

## 测试结果

- `tests/agent/test_agent_flow.py::test_color_recognition_debug_session_reset_from_ready`：通过（ready 态 reset 成功后 snapshot `state == "inactive"`、`steps == []`、`precheck == []`、`error is None`，并可重新 create；非 ready 态 reset 抛 `session_not_ready`）。
- `tests/gui/test_color_recognition_routes.py::test_color_recognition_session_reset`：通过（路由层返回 `state == "inactive"`、409/503 语义正确）。

合计 27 passed（`tests/agent/test_agent_flow.py` + `tests/gui/test_color_recognition_routes.py`）。

## 遗留

- 无。
