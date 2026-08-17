# 2026-08-17 新增 issue 完成状态标签 completed

## 背景

开发在 `building`/`sim` 分支完成，PR 合入后 issue 往往仍保持 OPEN（待合入 `main` 时统一关闭），从 GitHub 看板无法一眼看出该 issue 是否已完成。需要一个「完成」维度的状态标签。

## 修改文件

- GitHub 仓库：新增标签 `completed`（#2DA44E，绿色，描述「代码已完成（已合入 building/sim），issue 保持打开，待合入 main 后关闭」）
- `docs/agents/issue-tracker.md`：新增「完成状态标签（completed）」小节，约定 PR 合入 `building`/`sim` 时添加 `completed`、issue 不关闭；合入 `main` 时关闭 issue 作为最终态
- `docs/agents/triage-labels.md`：新增「状态标签」小节，说明 `completed` 是状态标签、不属于分诊角色
- `AGENTS.md`：在「更改提交」条目补充 completed 标签规则（合入 building/sim 时给关联 issue 加 completed 标签，issue 不关闭，合入 main 时关闭）

## 功能点

- 明确 `completed` 标签的语义与生命周期：合并时追加、issue 保持打开、合入 main 时关闭
- 明确与分诊五标签的关系：`completed` 是独立的状态维度，与 `ready-for-agent` 互不影响（不移除）

## 测试结果

无代码改动，未运行测试。

## 遗留问题或下一步计划

- 存量已合入 `building`/`sim` 的 OPEN issue 可回填 `completed` 标签（可选）
- 后续由提交方在合入时执行「添加 completed + 移除 ready-for-agent」的动作
