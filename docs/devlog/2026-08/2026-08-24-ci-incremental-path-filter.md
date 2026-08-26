# 2026-08-24 CI 增量路径过滤：PR 追加 push 不再全量重跑

## 背景与问题

`ci.yml` 的 `changes` job 原先每次都用 `git diff base...HEAD` 全量口径分类变更：只要 PR
历史里改过任何 `.py`，之后哪怕只 push 一份 `docs/*.md`，全量 diff 仍包含那些 `.py`，
`python=true`，四个下游 job 照样重跑。

## 变更点

- `changes` job 的 diff 基准改为增量口径：
  - `synchronize`（PR 追加 push）且 `github.event.before` 存在且在检出历史里可达
    → 用 `before...HEAD`，只看本次 push 新改的文件；
  - `opened`/`reopened`（无 before）、force push（before 为全零或 `git cat-file` 探测
    不可达）、`workflow_dispatch`（无 base）→ 回退原全量 `base...HEAD`，保守不漏；
  - `merge building 进 PR` 再 push：before 是 HEAD 的祖先，增量 diff 即 base 带入的
    变更，该跑的照跑；rebase 后 push：merge-base 回退到分叉点，等效全量重跑。
- 新增 `BEFORE_SHA` 环境变量与一行 `diff 基准` 日志输出，便于排查误跳/误跑。
- 路径归属 case 分类规则未动；不采用 workflow 级 `paths-ignore`（workflow 整体
  不触发时 required check 会永远 pending，job 级 `if:` 跳过才兼容）。

## 测试结果

- 从 ci.yml 原文提取 run 块，用仓库真实 git 历史本地验证六场景，全部符合预期：
  1. 增量 before=HEAD（diff 空）→ 四 job 全 false；
  2. 增量 before=HEAD~1（3 个 .md + 2 个 src/*.py）→ 仅 python=true；
  3. force push before 全零 → 回退全量；
  4. before 不可达 → 回退全量；
  5. workflow_dispatch 无 base → 四 job 全跑；
  6. opened 无 before → 全量 base...HEAD。
- CI 上本 PR（改 `.github/workflows/ci.yml`）按规则四 job 全跑，可验证 workflow
  语法与执行；增量跳过路径待合入后在真实 PR 追加 push 中观察。

## 遗留问题

- 增量语义下，上一轮失败的 job 在纯文档追加 push 后不会自动重跑，需手动
  Re-run failed jobs（增量过滤的固有行为，已在 issue 中说明）。
