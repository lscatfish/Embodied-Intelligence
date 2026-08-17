# Handoff：#377② 已实施两块，剩余 AgentContext 显式化与提交收尾

> 接上一篇 `docs/handoff/2026-08-14-架构深化-剩余377②.md`。本文只写增量状态，细节引用 issue/devlog/diff，不重复粘贴。

## 一句话背景

issue #429（sub(#377)②）三块经开发者讨论定案，其中**事件源转正 + AssemblyStepResult 收敛**已实施完成并通过全量测试；**AgentContext 显式化**按定案留作单独大票。所有改动仍停留在 `feat/arch-deepening` 工作区，**未提交**。

## 当前状态（接手时的事实）

- 分支 `feat/arch-deepening` @ `91135f9`，工作区改动：
  - M `src/embodied_agent/agent/tasks/visual_search.py`
  - M `src/embodied_agent/agent/tasks/assembly_step.py`
  - M `tests/agent/test_agent_flow.py`、`test_speech_parallel.py`、`test_visual_search.py`、`test_assembly_step_order.py`、`test_board_follow.py`
  - M `src/embodied_agent/agent/AGENTS.md`、`tests/AGENTS.md`、`tools/README.md`、`tools/vm_smoke_server/README.md`
  - D `tests/replay/test_replay_parser.py`
  - ?? `docs/devlog/2026-08/2026-08-14-issue429-事件源转正与结果收敛.md`
- 验证：`uv run pytest tests/ -q` = **1517 passed, 2 skipped**（全绿）；`ruff check` / `ruff format --check` 改动文件全过；`git diff --check` 干净。
- 上一篇 handoff 写的 1531 passed 与现在的 1517 差异 = 被删的 `test_replay_parser.py` 14 条测试（其依赖的 `tools/replay_parser` 已随 #435/#436 删除，测试文件是漏删遗留，本次已清理）。
- 变更明细与测试记录见 devlog：`docs/devlog/2026-08/2026-08-14-issue429-事件源转正与结果收敛.md`。

## 已完成（不要再重做）

1. **重拍延时参数化**：`VisualSearcher(ctx, *, retry_delay_s=1.0)` 取代模块常量 `_RETRY_DELAY_S`；测试去掉 monkeypatch fixture，`_make_ctx` 传 `retry_delay_s=0.0`。
2. **orchestrator 事件源转正**：`test_agent_flow.py` 新增 `drive_orchestrator`（后台 `create_task(orch.run())` → `sleep(0)` 等回调注册 → 退出取消）；24 处直打 `_on_wakeup/_on_asr` 全部改走 `ctx.speech.emit_wakeup()/emit_asr()`；orchestrator 生产代码零改动。
3. **AssemblyStepResult 收敛**：删除 `success` 字段，失败判定收敛为 `failure is not None`；生产 6 处构造点清理，16 处测试断言等价替换（`success is True → failure is None`，`success is False → failure is not None`）。
4. **replay_parser 遗留清理**：删除 `tests/replay/test_replay_parser.py`；同步 `tests/AGENTS.md`、`tools/README.md`、`tools/vm_smoke_server/README.md` 里的活文档悬空引用（ADR/archive/历史 devlog 属冻结历史，保留）。

## 剩下要做的事（按顺序）

1. **提交**：用户 review 工作区后**自行 commit**（本会话明确约定 agent 不代提交）。两件事在 devlog 同一文件交织，建议一个 commit：
   `fix(agent): issue #429 事件源转正与结果收敛，清理 replay_parser 遗留测试`
2. **#377② 最大块：AgentContext 显式化**——单独定案后实施。涉及 21 处 `check_cancel`、3 种测试上下文形态（StepCtx / make_ctx / _Context）、`board_follow`/`visual_search` 构造期注入与 6 处 None 检查；健康监控已不依赖 AgentContext（#377① 已落地）。Q1 已定 B=拆开，这块需要一次专门的设计对齐/grilling。
3. **全批收尾**（沿用上一篇）：全批完成后 `feat/arch-deepening` 一次 PR 回 `building`；关闭已合并母/子 issue；清理已合并分支与 worktree；#429 待上述提交后更新/关闭。

## 已定案约定（沿用）

- 本任务**不开子代理**；直接在本分支 `feat/arch-deepening` 完成。
- Q1=B（拆票）、Q2=A（只删 `success`，已做）、事件源走 `drive_orchestrator` + `emit_*`（已做）。
- 行为锁断言不动：`test_agent_flow.py`（TestAssemblyTask/TestOrchestrator/TestFuzzyStopPriority）、`test_assembly_step_order.py`、`test_visual_search.py`、`test_board_follow.py`；本次只做了 `success` 的等价替换，没有改行为断言。
- 任务流程、失败分支、播报文案、状态迁移全部零变化。
- 根 AGENTS.md 纪律照旧：只用 `uv`；禁止裸 `uv sync`；模块文档先行；代码与文档同步 commit；devlog 必写。

## 关键引用

- 上一篇 handoff：`docs/handoff/2026-08-14-架构深化-剩余377②.md`
- issue：#429（三块现状 + Q1/Q2 正文）、母 issue #377
- 本次 devlog：`docs/devlog/2026-08/2026-08-14-issue429-事件源转正与结果收敛.md`
- 领域权威文档：`docs/任务二全流程与误差修正体系.md` §1（任务二第 4 步「逐条执行」）
- 流水线技能：`.claude/skills/serial-issues/SKILL.md`

## 环境注意

- 本会话执行 `uv run ...` 会被 workspace-write 沙箱拒绝（uv 缓存目录 `C:\Users\<user>\AppData\Local\uv\cache` 在工作区外），按提示用 `danger-full-access` 重试一次即可；文件读写/删除在项目目录内正常。

## suggested skills

- `grilling` —— AgentContext 显式化设计定案（场景定位先行，先确认改哪个场景哪一步）
- `serial-issues`（仓库内 `.claude/skills/serial-issues/SKILL.md`）—— 继续流水线
- `code-review` —— 提交前或 PR 评审
- `git-committer` —— 若后续用户授权大量变更分组提交
