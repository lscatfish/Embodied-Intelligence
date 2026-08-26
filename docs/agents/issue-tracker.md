# Issue 追踪：GitHub

本仓库的 Issue 和 PRD 托管在 GitHub Issues。所有操作使用 `gh` CLI。

## 操作约定

- **创建 Issue**：`gh issue create --title "..." --body "..."`，多行 body 用 heredoc。
- **查看 Issue**：`gh issue view <number> --comments`，配合 `jq` 过滤评论并获取标签。
- **列出 Issue**：`gh issue list --state open --json number,title,body,labels,comments --jq '[.[] | {number, title, body, labels: [.labels[].name], comments: [.comments[].body]}]'`，配合 `--label` 和 `--state` 过滤。
- **评论**：`gh issue comment <number> --body "..."`
- **添加/移除标签**：`gh issue edit <number> --add-label "..."` / `--remove-label "..."`
- **关闭**：`gh issue close <number> --comment "..."`

仓库由 `git remote -v` 自动推断——在克隆目录内运行 `gh` 时自动识别。

## 完成状态标签（`completed`）

开发在 `building`/`sim` 分支完成，issue 的关闭滞后于代码合入，因此用 `completed` 标签标记「代码已完成、待合入 main 后关闭」：

- **PR 合入 `building`/`sim`** → 为关联 issue 添加 `completed` 标签；issue **不关闭**。
- **合入 `main`** → 关闭 issue 作为最终态；`completed` 标签保留作为完成记录。

`completed` 是状态标签，不属于分诊角色（分诊五标签见 `triage-labels.md`）。

## 常开票（`standing-guidance`）

长期指导票常开不关闭，AI 开工前先读（人类无需记文件位置）。维护纪律：

- **body 即唯一状态源**：状态变化直接编辑 body 表格，不追加评论堆状态；
- **评论只做一行通知**（"日期：xx 更新"）；方案与长文一律不进评论；
- **长度红线**：body 超一屏即拆子票/瘦身，索引票永远薄；
- 现有：#680（插拔规范落地追踪）、#689（测试治理）。新常开票须先在使用者文档（AGENTS.md 对应条目）登记入口。

## 子票与母票

- **方案讨论进子票**：模块迁移/大改动的扫描、方案、技术决策在子票内完成，母票（里程碑/追踪票）只回写一行结论与链接；
- **一 PR 一主题**；PR 必须链接全部相关 issue；
- **建票即挂里程碑**：新 issue 创建时指派到对应里程碑（插拔式模块化架构 / 测试治理与兼容收敛 / 趋向智能 等），无对应里程碑的挂最近似的治理类里程碑或在评论说明不挂的理由；
- 工作过程中发现的 bug、文档不兼容：开新 issue，不顺手混入在途 PR；
- 决策不落档 = 未决：会话里达成的共识必须写成 issue 评论才可作为施工依据。
- 一定是挂github的原生sub-issue

## PR 作为分诊入口

**PR 作为请求入口：否。**（若本仓库将外部 PR 视为功能请求，设为 `yes`；`/triage` 会读取此标志。）

设为 `yes` 时，PR 走与 Issue 相同的标签和状态流程，使用 `gh pr` 对应命令：

- **查看 PR**：`gh pr view <number> --comments` 和 `gh pr diff <number>`。
- **列出外部 PR 进行分诊**：`gh pr list --state open --json number,title,body,labels,author,authorAssociation,comments`，仅保留 `authorAssociation` 为 `CONTRIBUTOR`、`FIRST_TIME_CONTRIBUTOR` 或 `NONE` 的（排除 `OWNER`/`MEMBER`/`COLLABORATOR`）。
- **评论/标签/关闭**：`gh pr comment`、`gh pr edit --add-label`/`--remove-label`、`gh pr close`。

GitHub 的 Issue 和 PR 共享编号空间，裸 `#42` 可能是任一——先 `gh pr view 42`，失败则 `gh issue view 42`。

## 技能指令映射

- 技能说"发布到 Issue 追踪器" → 创建 GitHub Issue。
- 技能说"获取相关工单" → `gh issue view <number> --comments`。

## Wayfinding 操作

供 `/wayfinder` 使用。**地图**是一个 Issue，**子工单**作为其子 Issue。

- **地图**：标记 `wayfinder:map` 的单个 Issue，包含笔记/已有决策/迷雾正文。`gh issue create --label wayfinder:map`。
- **子工单**：通过 GitHub 子 Issue 关联到地图（`gh api` 子 Issue 端点）。若子 Issue 未启用，在地图正文的任务列表中添加子项，并在子项正文顶部写 `Part of #<map>`。标签：`wayfinder:<type>`（`research`/`prototype`/`grilling`/`task`）。认领后分配给驱动开发者。
- **阻塞**：使用 GitHub **原生 Issue 依赖**——规范的、UI 可见的表示。通过 `gh api --method POST repos/<owner>/<repo>/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>` 添加边，其中 `<blocker-db-id>` 是阻塞方的数字 **数据库 id**（`gh api repos/<owner>/<repo>/issues/<n> --jq .id`，_不是_ `#number` 或 `node_id`）。GitHub 通过 `issue_dependencies_summary.blocked_by` 报告（仅未关闭的阻塞方——实时门控）。若依赖不可用，回退到子项正文顶部的 `Blocked by: #<n>, #<n>` 行。所有阻塞方关闭后工单解除阻塞。
- **前沿查询**：列出地图的未关闭子项（`gh issue list --state open`，限定在地图的子 Issue/任务列表内），排除有未关闭阻塞方（`issue_dependencies_summary.blocked_by > 0`，或 `Blocked by` 行中有未关闭 Issue）或已有受让人的；按地图顺序取第一个。
- **认领**：`gh issue edit <n> --add-assignee @me`——会话的首次写操作。
- **解决**：`gh issue comment <n> --body "<答案>"`，然后 `gh issue close <n>`，再在地图的"已有决策"中追加上下文指针（gist + 链接）。
