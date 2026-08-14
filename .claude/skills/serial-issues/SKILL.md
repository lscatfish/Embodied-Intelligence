---
name: serial-issues
description: 串行 issue 处理流水线。每个 issue 先 grilling 达成共识，再落 sub-issue 与集成分支，派整票子代理走完 implement 全流程到 PR，主会话收口合并后进入下一个。
disable-model-invocation: true
---

# 串行 Issue 处理流水线

**Leading word: 共识** — 每个 issue 先烤到共识再动手；没有共识不建分支、不派实施。

**红线：**

- **实施子代理只允许派遣四类专员代理**：`code-review-spec` 与 `code-review-standards`（双轴评审）、`git-committer`（分组提交）、`doc-editor`（文档修改）。实施工作本身由子代理本人完成，不得再派实施代理；专员代理不得再派任何代理。
- **子分支 PR 的 base 永远是集成分支**，不直接 PR 到 building/main。
- **合并只在主会话执行**，子代理到 `gh pr create` 为止。

## 前置

- 一批已发布的 GitHub issue，每个含验收标准与推荐顺序；未发布先用 `to-spec` / `improve-codebase-architecture` 补齐
- 推荐顺序的排序原则：**先小后大、先地基后上层、同片代码连续改**；有依赖的排好前后置

## 工作流

对每个 issue 按顺序跑一遍步骤 1–4，全部完成再进入下一个。每步确认完成 criterion 为真再前进。

### 1. 烤共识

调用 `grilling` 技能，只烤当前 issue 的设计树（归宿、语义、拆分、边界）。

- 需要事实先派 Explore 子代理查证——事实是主会话的职责，不问用户
- 一次烤一个 issue，烤到能直接动手的深度（接口形状、文件级改动面、测试策略）
- 顺带发现的不一致（文档与实现漂移等）记入对应 issue，不顺手改

**完成 criterion:** grilling 前沿清空，用户明确确认达成共享理解。

### 2. 落方案

把定案方案固化到 issue 体系与分支：

- 建 sub-issue（一个或多个）：标题 `sub(#<母编号>)：<主题>`，正文 = 定案设计（逐条）+ 待替换/新增位置 + 验收标准 + 工作流约定，打 `ready-for-agent` 标签
- 母 issue 评论同步定案方案要点与集成分支名
- 基于 `building` 开集成分支 `feat/issue-<母编号>-<slug>` 并推送远端

**完成 criterion:** sub-issue 已建、母 issue 有方案评论、集成分支在远端存在。

### 3. 派实施

用 Agent 工具派 code-implementer（或等价实施子代理），在集成分支上开出子分支完成实现。

- prompt 必须自包含，依次写入：
  1. 先读清单：implement 技能文件、根 AGENTS.md、`gh issue view <子编号>` 与 `<母编号> --comments`、涉及源码文件及其模块 AGENTS.md、相关既有测试
  2. 定案设计全文（照此实施，不重新设计）
  3. git 工作流：从集成分支开 `feat/issue-<子编号>-<slug>`，PR base = 集成分支
  4. 验收标准：测试命令全绿、ruff check/format、devlog（`docs/devlog/<YYYY-MM>/`）、文档同步
- 子代理走完 implement 全部流程，到 `gh pr create` 为止，**不合并**；评审、分组提交、文档修改可派四类专员代理（见红线）

**完成 criterion:** PR 已开、base 指向集成分支、CI/本地测试全绿、devlog 已写。

### 4. 收口合并

主会话审查并合并，然后推进依赖链：

- 审查 PR：diff 抽查、测试结果、行为差异清单是否与方案一致；不合格退回子代理在子分支上修改，主会话不代改
- 合并子 PR → 集成分支；该母 issue 的全部 sub-issue 合并完后，集成分支 PR → `building` 并合并
- 关闭 sub-issue 与母 issue（PR 正文 `Closes #` 或手动 `gh issue close`）
- 清理：删本地与远端已合并分支，`git fetch --prune` 复核

**完成 criterion:** `building` 已含该 issue 全部变更、母子 issue 全关、无已合并分支残留。

## 适用场景

- 一批 issue 有依赖顺序，或每个都需要先与用户对齐设计再实施
- 用户明确要求逐个处理、逐个共识

## 替代方案

- 多项独立 issue 并行开发 → `parallel-issues`
- 单 issue 快速修复 → 主会话直接做，不建集成分支、不派子代理
