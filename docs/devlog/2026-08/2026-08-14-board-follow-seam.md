# 2026-08-14 board-follow 接缝擦净（issue #390，#378 唯一 sub-issue）

## 修改文件

- `src/embodied_agent/agent/workspace.py`：`BoardAdjudication.selected_xy` → `tray: TrayObject | None`；新增 `BoardFollowTrigger`/`BoardAbortReason` 两个 StrEnum（字面量与原字符串逐位一致）；`follow_trigger` 返回枚举、`follow_board` 候选入参改 `Sequence[TrayObject]`、中止原因改枚举；`WorkspaceObject` 新增 `constellation_key`（英文缝键唯一生产者）；`tray_constellation` 与锚点槽查询两处手拼键改调生产者
- `src/embodied_agent/agent/tasks/board_follow.py`：删除 `BoardFollowOutcome` 与两处手工互转，`resolve`/`resolve_recovery` 直接透传 `BoardAdjudication`；`resolve_recovery` 触发词改 `BoardFollowTrigger.SEARCH_RECOVERY`
- `src/embodied_agent/agent/tasks/assembly_step.py`：`AssemblyStepResult.abort_reason` 类型改 `BoardAbortReason | None`；`tray_key` 手拼改 `constellation_key`
- `src/embodied_agent/agent/tasks/assembly_task.py`：`_ABORT_REASON_TEXT` 键改 `BoardAbortReason` 枚举，删除 `.get(..., "托盘位姿不确定")` 兜底（查不到当场 KeyError，宁停不猜）；播报文案文本不动
- `src/embodied_agent/calibration/board_observation.py`：两处槽缝键手拼改调生产者（新增 calibration→agent 的 `WorkspaceObject` import 边）
- `src/embodied_agent/calibration/compensation_session.py`：样本落盘 `tray_key` 手拼改调生产者（落盘字符串逐位不变，schema 兼容）
- `tools/place_verify/verify_session.py`：`tray_key` 手拼改调生产者（tools→src 单向依赖合法）
- 测试适配：`tests/agent/test_workspace.py`（follow_board 入参改 TrayObject/枚举，断言改枚举成员，观测构造走生产者）、`tests/agent/test_visual_search.py`（abort_reason 断言改枚举成员）、`tests/agent/test_board_follow.py`（锚点构造走生产者）
- 文档：`agent/AGENTS.md`（workspace/board_follow 文件地图条目 + resolve 返回类型条目）、`calibration/AGENTS.md`（board_observation/compensation_session 条目）

## 功能点

- 裁决结果类型唯一：`BoardFollowOutcome` 全仓库零残留，调用方直接消费 `BoardAdjudication`（字段语义不变：action/tray/transform/reason）
- 原因词枚举化：trigger 4 词（ambiguity/position_deviation/frame_angle_jump/search_recovery）与 abort 4 词（misidentification/unreconstructable/no_prior/persist_failed）分两个 StrEnum；不动会话侧 fail_code、gui 侧 code、CompensationSessionError
- 英文缝键唯一生产者：`WorkspaceObject.constellation_key`；src/tools/tests 手拼 "T_" 键零残留；私有 `_key`（中文内部键）本票不动

## 行为零变化声明

- 裁决逻辑、阈值、播报文案文本、日志文本、落盘字符串格式全部逐位不变
- StrEnum 保证 f-string/str() 渲染即字面量（"ambiguity" 等），日志文本不变
- 候选选中语义不变：旧链路「workspace 选 xy → resolve 按 xy 反查最近对象」等价于「workspace 直接选对象」（选中 xy 必为池内某对象坐标，最近者即该对象）

## 测试结果

- `uv run pytest tests/ -q`：1460 passed, 2 skipped（skip 为既有项）
- 行为锁全绿：test_board_follow.py（含 TestAbortSpeech）、test_workspace.py::TestAbortNeverCommits、test_visual_search.py::TestExecutorRecovery、test_compensation_session.py::TestSessionBoardFollow、test_compensation_store.py、tests/replay/test_e2e_replay.py
- `uv run ruff check src/ tests/ tools/` 与 `ruff format`：通过

## 遗留问题

- 新增 calibration→agent 依赖边（board_observation/compensation_session import WorkspaceObject）：定案指定生产者住 workspace.py 所致；如需严格分层可后续把 WorkspaceObject 下沉到更底层模块
- workspace 内部中文键（"T_红"）→ 英文统一：另立小票（见 #378 评论）
