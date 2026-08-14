# 2026-08-14 TaskActivity 结构化事件 + GUI 硬切换（issue #393）

## 背景

issue #393（#371 唯一 sub-issue）：任务二对外可见状态原走「事件 → 播报文案 →
speech wire 日志回流 → GUI 正则/子串匹配解析回事件」回路；本票改为任务层发
TaskActivity 结构化事件、GUI 纯投影。**播报文案逐字不变、任务流程不变**——
文案改由事件渲染，渲染产出与现文案逐位相同。

## 修改文件

- `src/embodied_agent/agent/tasks/task_activity.py`（新增）：`TaskActivity`/
  `TaskActivityKind` 事件类型（kind/step/total/中文颜色/reason/abort_reason）；
  `announcement_text()` 渲染播报文案（逐字锁定）；`payload()` 为 GUI 投影消费
  形态。叶模块零 src 依赖（protocols 仅 TYPE_CHECKING 引用，防导入环）。
  `_ABORT_REASON_TEXT` 从 assembly_task 收编至此（单一事实源）。
- `src/embodied_agent/agent/protocols.py`：`GuiProtocol` 新增
  `push_activity(activity)`；`push_progress` 退役删除。
- `src/embodied_agent/agent/tasks/assembly_task.py`：全部发射点改经
  `_emit_activity`（总起句 recap、步首 step_started、五失败分支
  step_skipped/step_failed 带 reason+abort_reason、对齐失败 align_failed、
  完成 task_completed、成功 step_completed 收编旧 push_progress）；
  五个失败分支文案收敛为事件渲染。`assembly_step.py` 不动。
- `src/embodied_agent/gui/server.py`：`push_progress`/`robot.progress` 删除，
  新增 `push_activity` 只交展示层投影（不新增 Socket 事件）。
- `src/embodied_agent/gui/task_image_presentation.py`：硬切换——`_STEP_RE`/
  `_RECAP_STEP_RE`/`_RECAP_TOTAL_RE` 三正则与 `_observe_skip_announcement`
  全删；agent recap/pick_place/place_failed 日志解析与 speech speak 消费分支
  全删；`observe_progress` 删除；新增 `observe_task_activity` 事件投影
  （recap→recapping_assembly、step_started→starting_assembly_step、
  step_skipped/step_failed→pending last_result、step_completed→只补编号）。
  task_image.snapshot/upsert/activity 三事件载荷形状不变，前端零改动。
- 测试：`tests/agent/test_task_activity.py`（新增，渲染逐字锁 + payload 契约）；
  `tests/gui/test_task_image_presentation.py`（三个文案解析用例改事件驱动、
  断言语义不变，新增 step_completed/step_failed 投影用例）；
  `tests/agent/test_same_color_placement_confirmation_repro.py`（_Gui fake
  改 push_activity）。
- 文档（同 commit 纪律）：`gui/AGENTS.md`（事件表去 robot.progress、投影
  来源描述）、`agent/AGENTS.md`（文件地图加 task_activity.py、protocols 与
  assembly_task 条目）。

## 新增/变更的功能点

- 任务二步骤级状态单一事实源：TaskActivity 事件同时驱动 Announcer 播报
  （文案由事件渲染）与 GUI activity 投影。
- `push_progress` / `robot.progress` / 三正则 / `_observe_skip_announcement`
  全部退役（前端对 robot.progress 零消费已证实）。

## 测试结果

- `uv run pytest tests/ -q`：1477 passed, 2 skipped（首轮 1 例
  `test_waypoint_zones.py::test_zones_label_comes_from_note` 在 xdist 并行下
  抖动失败，单跑/整目录/全量复跑均通过，与本 diff 零交集）。
- 回放 e2e（tests/replay/，含 spoken 精确断言行为锁）：40 passed，文案零变化。
- `uv run ruff check src/ tests/` 与 `ruff format --check`：通过。
- grep 锁：task_image_presentation.py 无正则、无中文子串匹配。
- 前端未改动，无需构建。

## 遗留问题或下一步

- tests/replay/conftest.py 的 ctx 接线 `gui=None`，不存在 GuiProtocol fake，
  无需同步（issue 正文所述 fake 实际不存在）。
- `align_failed`/`task_completed` 事件推送但 GUI 不投影（无对应前端 code），
  终态仍由 observe_state 收口；如后续要展示对齐失败需先加前端 i18n code。
- 合并由主会话执行（PR base = feat/issue-373-env-atomic-write）。
