---
name: serial-issues
description: 批量 issue 处理流水线。每个 issue 先场景定位 + grilling 达成共识，再落 sub-issue 与单一开发主线，派整票子代理（worktree 隔离）走完 implement 全流程到 PR，主会话收口合并后进入下一个；文件面零重叠的 issue 可并行施工。
disable-model-invocation: true
---

# 批量 Issue 处理流水线

**Leading word: 共识** — 每个 issue 先烤到共识再动手；没有共识不建分支、不派实施。

## 红线

- **实施子代理只允许派遣四类专员代理**：`code-review-spec`、`code-review-standards`（双轴评审）、`git-committer`（分组提交）、`doc-editor`（文档修改）。实施工作由子代理本人完成，不得再派实施代理；专员代理不得再派任何代理。
- **单一开发主线**：一批 issue 共用一条集成分支（语义名，如 `feat/arch-deepening`），不每条 issue 开一条——否则主线间互相并入会滚得一团乱。子分支 PR 的 base 永远是这条主线，不直接 PR 到 building/main。
- **合并只在主会话执行**，子代理到 `gh pr create` 为止。
- **单写者**：实施代理施工期间，主会话不得对同一工作目录执行任何 git 写操作（checkout/reset/branch -D/pull/stash）。否则会卷走代理的未提交改动。

## 前置

- 起点通常是一次 `improve-codebase-architecture`：它产出 N 个候选（issue）+ 推荐顺序。
- 一批已发布的 GitHub issue，每个含验收标准与推荐顺序；未发布先用 `to-spec` 补齐。
- 推荐顺序排序原则：**先小后大、先地基后上层、同片代码连续改**；有依赖的排好前后置。评审报告给的「摩擦点」只是候选，不是命令——grilling 阶段会反复证伪。

## 工作流

对每个 issue 按顺序跑步骤 1–4，全部完成再进入下一个。每步确认完成 criterion 为真再前进。

### 0. 场景定位（grilling 之前，必做）

先把「这票改的是哪一步、哪个场景、哪块代码的功能」讲给用户，等用户确认「懂了、方向对」再进 grilling。用户（和未来的评审者）最怕的是「看不懂改动对应什么业务」——这比方案本身更早成为阻塞点。用权威领域文档（如 `docs/任务二全流程与误差修正体系.md`）锚定场景，说清：动的机制、所在的管线步骤、**不碰**的东西。

### 1. 烤共识

调用 `grilling` 技能，只烤当前 issue 的设计树（归宿、语义、拆分、边界）。

- 需要事实先派 Explore 子代理查证——事实是主会话的职责，不问用户；**只读代理也必须交代「禁止任何 git 写操作」**。
- 一次烤一个 issue，烤到能直接动手的深度（接口形状、文件级改动面、测试策略）。
- **拦下误诊**：评审报告里「巧合同值」「看着像其实不一样」的重复，烤的时候用一条标准证伪——「一个变了，另一个该不该跟着变？」答案是不该，就各留各的，不收编。宁可把 issue 收缩成一小块或直接关掉，也不为统一而统一。
- 顺带发现的不一致（文档与实现漂移等）记入对应 issue，不顺手改。

**完成 criterion:** grilling 前沿清空，用户明确确认达成共享理解。

### 2. 落方案

把定案方案固化到 issue 体系与分支：

- 建 sub-issue（一个或多个）：标题 `sub(#<母编号>)：<主题>`，正文 = 定案设计（逐条）+ 待替换/新增位置 + 验收标准 + 工作流约定，打 `ready-for-agent` 标签。**拆分从简**：默认单 sub-issue；只有「纯搬迁 vs 语义变化」风险等级确实不同才拆两个。
- 母 issue 评论同步定案方案要点与主线分支名。
- 主线分支：基于 `building` 开语义命名（如 `feat/arch-deepening`），一条管全批；**不要用第一个 issue 的编号命名**（如 `feat/issue-373-...`），否则 merge commit 历史会误导后人以为只改了那一件事。

**完成 criterion:** sub-issue 已建、母 issue 有方案评论、主线在远端存在。

### 3. 派实施

用 Agent 工具派 code-implementer（或等价实施子代理）。prompt 必须自包含，依次写入：

1. 先读清单：implement 技能文件、根 AGENTS.md、`gh issue view <子编号>` 与 `<母编号> --comments`、涉及源码文件及其模块 AGENTS.md、相关既有测试、权威领域文档
2. 场景定位 + 定案设计全文（照此实施，不重新设计）
3. git 工作流：从主线开 `feat/issue-<子编号>-<slug>`，PR base = 主线
4. 验收标准：测试命令全绿、ruff check/format、devlog（`docs/devlog/<YYYY-MM>/`）、文档同步

**并行规则**（文件面零重叠才可并行）：

- 每个实施代理开独立 `git worktree`（统一建在 `.agents\worktree\` 下，如 `.agents\worktree\ei-<编号>`），只在自己目录内工作，**禁碰主目录与其它 worktree**（连读文件都不行——参考内容自己 worktree 里都有）。
- 派工前核对文件面：有擦碰就串行排队，不做「基本不碰」的乐观并行。
- 主目录永远留给主会话做合并与验证。
- worktree 缺 `.venv`（gitignore 不随 worktree），代理先 `uv sync --extra speech --extra dev --extra vision` 自建环境；环境或测试因缺失文件跑不起来时**如实降级并标注「全量未验证」**，不许绕道主目录。
- 子代理走完 implement 全流程，到 `gh pr create` 为止，**不合并、不自评审**；分组提交可派 `git-committer`、文档修改可派 `doc-editor`。

**完成 criterion:** PR 已开、base 指向主线、测试全绿（或如实标注验证程度）、devlog 已写。

### 4. 评审（主会话派，实施代理不审）

PR 回来后，主会话派评审专员，按改动大小分级：

- **普通票**：派**单个**评审代理，双轴（Spec + Standards）同审。
- **特大票**（多模块、数百行 diff、带行为变化）：双轴各派一个，并行。
- 评审代理**不跑 pytest**（实施已跑过）；只读、禁改文件。

评审发现的**传递协议**（保护主会话上下文）：

- 评审代理把完整发现写成 MD 落到 `%TEMP%`（如 `review-<PR号>-<axis>.md`），最终回复只回一行：`做完了，文档在 <路径>，结论：<通过|有发现 N 条>`。
- 主会话把 MD 路径原样转给实施代理；实施代理自己读文档、逐条处置（修复或书面驳回）、回归测试、回报「每条发现一行：处置 + 一句话」。

### 5. 收口合并

主会话合并（不代改代码，不合格退回子代理在子分支上改）：

- 合并子 PR → 主线；有并行 worktree 时，合并顺序自己定，冲突自己解。
- 每合并一个 PR，主线跑一次全量 `pytest` 确认无回归。
- **收尾合并时机**：全批完成才把主线 PR 回 `building` 并合并，不逐个合——中途每个 issue 都只在主线内累积。
- 关闭 sub-issue 与母 issue（PR 正文 `Closes #<issue-number>`）。
- 清理：删本地与远端已合并分支 + worktree（`git worktree remove` + `prune`），`git fetch --prune` 复核。

**完成 criterion:** `building` 已含全批变更、母子 issue 全关、无已合并分支/worktree 残留。

## 常见坑（实战踩过）

- **主会话施工期切分支 = 事故**：卷走代理未提交改动（checkout/reset 都算）。代理施工时主会话只读，合并动作等代理报告「PR 已开、工作区干净」再做。
- **`code-implementer-med` 可能不可用**：某些模型环境报「不支持 coding plan」或 max_tokens 超上限，直接回退普通 `code-implementer`。
- **评审代理污染上下文**：让评审代理直接把发现灌进回复会烧穿主会话上下文——MD 落盘 + 一行回复是必须的协议，不是可选项。

## 适用场景

- 一批 issue 有依赖顺序，或每个都需要先与用户对齐设计再实施
- 用户明确要求逐个处理、逐个共识

## 替代方案

- 单项独立 issue 快速修复 → 主会话直接做，不建主线、不派子代理
- 无共识价值的机械小票（删目录、改键语言）→ 单 general-purpose 代理在 worktree 里批量清掉
