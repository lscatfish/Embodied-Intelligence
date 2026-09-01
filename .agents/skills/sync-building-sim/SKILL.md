---
name: sync-building-sim
description: 同步长期分支 building 与 sim：开 PR 把 sim 合入 building（冲突时本地临时分支预合并解决），合并后两分支各自快进收敛到同一提交——同哈希同内容。building 走 PR 收口、sim 直接推送；历史只增不改，禁止 rebase 与强推。**已停用（2026-09-02）：sim 分支冻结，本技能不再执行，仅保留作历史回溯。**
disable-model-invocation: true
---

# sync-building-sim

> ⚠️ **已停用（2026-09-02）**：sim 分支已停用冻结，building↔sim 同步流程不再执行。本文保留仅作历史回溯，不再调用。

协助完成 building ↔ sim 双向同步。调用即视为明确指示：完成同步、合入并推送。单向请求（如"把 sim 同步进 building"）走同一流程——流程总是让两分支收敛到同一提交。

两个环境事实，决定流程形态：

- **building 受仓库规则保护**：直接 push 被拒（GH013），一切变更必须经 PR（必需检查通过后合并）。
- **sim 可直接推送**。

原理：合并提交有两个父提交。同步的收敛形态 = GitHub 生成一个同步合并提交，随后 sim 快进追上——building 历史每轮只多一个合并提交，sim 零新提交，最终两分支同一提交、同一哈希、内容完全一致。

## 前置检查

1. 同步远端，确认两分支与远端一致：
   ```bash
   git fetch origin --prune
   git -C D:/code/Embodied-Intelligence rev-parse building origin/building sim origin/sim
   ```
   完成判据：两对哈希两两相同。不一致时：building 落后先快进（`git -C D:/code/Embodied-Intelligence merge --ff-only origin/building`）；sim 落后/领先直接推送或快进到远端（sim 可直推）；building 有未推送的本地提交时停下报告（无法直推）。
2. 用 `git worktree list` 确认布局：根目录检出 building、`.agents/worktree/sim` 检出 sim。不符时按实际布局改写后续命令路径，并向用户说明。
3. 确认两个 worktree 工作区干净（输出为空）：
   ```bash
   git -C D:/code/Embodied-Intelligence status --porcelain
   git -C D:/code/Embodied-Intelligence/.agents/worktree/sim status --porcelain
   ```
   有未提交改动时停下询问，不得擅自 stash 或丢弃。
4. 预览当前分叉并汇报：
   ```bash
   git rev-list --left-right --count building...sim
   ```

## 同步步骤（无冲突快路，首选）

全部命令用 `git -C` 指定 worktree，与会话当前目录无关。

1. **开同步 PR**：
   ```bash
   gh pr create --base building --head sim \
     --title "chore(sync): 同步 sim → building（YYYY-MM-DD）" \
     --body "<同步范围：分叉数、sim 侧贡献要点、Refs 关联 issue>"
   ```
2. **检查可合并性**：
   ```bash
   gh pr view <PR号> --json mergeable --jq .mergeable
   ```
   `MERGEABLE` → 继续；`CONFLICTING` → `gh pr close <PR号>` 后转下方冲突路；`UNKNOWN` 等几秒重查。
3. **等 CI 必需检查通过后合并**：
   ```bash
   gh pr checks <PR号> --watch
   gh pr merge <PR号> --merge
   ```
   - 合并方式只用 `--merge`（`--squash` 丢结构、`--rebase` 重写历史，都不允许）。
   - 必需检查被既有已知失败（如 e2e 环境/负载敏感用例，#949、#733 已登记）阻塞时，改用 `gh pr merge <PR号> --merge --admin` 放行，并在最终汇报中说明放行原因。
4. **两分支快进收敛**：
   ```bash
   git fetch origin
   git -C D:/code/Embodied-Intelligence merge --ff-only origin/building
   git -C D:/code/Embodied-Intelligence/.agents/worktree/sim merge --ff-only origin/building
   git -C D:/code/Embodied-Intelligence/.agents/worktree/sim push origin sim
   ```
   完成判据：`git rev-parse building sim origin/building origin/sim` 四者输出同一哈希。任何 `--ff-only` 失败 = 仓库实际状态与流程假设不符：停止，报告，等待指示。

## 单侧领先退化路

前置检查分叉形如 `N 0`（building 领先、sim 无独有提交，sim 严格落后）时，无需 PR——sim 直接快进到 building 并推送：

```bash
git -C D:/code/Embodied-Intelligence/.agents/worktree/sim merge --ff-only origin/building
git -C D:/code/Embodied-Intelligence/.agents/worktree/sim push origin sim
```

完成判据同快路（四引用同哈希）。

对称情形（sim 领先、building 无独有提交，分叉 `0 N`）**不走退化路**：仍开同步 PR，由 GitHub 在 building 上生成同步合并提交——building 无法直推，必须经 PR 留痕。

## 冲突路（可合并性为 CONFLICTING，或需本地跑测试验证后再合入）

`<SYNC>` = `sync/building-sim-YYYYMMDD`（当天日期）。

1. **建临时分支并合并 sim —— 全程唯一可能冲突的一步**：
   ```bash
   git -C D:/code/Embodied-Intelligence switch -c <SYNC> building
   git -C D:/code/Embodied-Intelligence merge sim -m "chore(sync): 同步 sim → building（YYYY-MM-DD）"
   ```
   有冲突：解决（需要方法论时加载 resolving-merge-conflicts 技能），`git add` 后 `git commit --no-edit`。
2. **本地验证**：
   - `git merge-base --is-ancestor sim HEAD` 必须通过（sim 全部提交已入合并结果）。
   - `git diff HEAD^1 HEAD --stat` 应恰好是 sim 侧贡献的文件（合并相对 building 引入的差集）。
   - 注意：`git diff sim HEAD` 此时**不为空是正常的**（含 building 独有内容）；"树完全一致"只在收尾收敛后成立。
   - 按变更范围跑测试（默认 `uv run pytest --testmon`）；遇到既有已知失败时单跑复测，合并前后表现一致即与本次同步无关。
3. **推送并开 PR**：`git push origin <SYNC>` → `gh pr create --base building --head <SYNC> ...` → CI 通过后 `gh pr merge --merge`（同快路第 3 步）。此路径的 GitHub 合并提交会包住本地合并提交，历史多一个节点，可接受。
4. **收敛**：同快路第 4 步。
5. **清理**：`git branch -d <SYNC>` + `git push origin --delete <SYNC>`。

## 放弃路径

- 快路：`gh pr close <PR号>`，本地无残留状态。
- 冲突路本地合并后放弃（合并提交未推送前）：冲突中 `git merge --abort`；已提交则 `git switch building`、`git branch -D <SYNC>`。
- 冲突路 PR 已开未合：`gh pr close <PR号>`，并删除本地与远端临时分支。

## 记录

- 纯同步（无手工冲突解决）不写 devlog；发生手工冲突解决时，把冲突文件与取舍写入当天 devlog。
- 同步事实以同步合并提交与 PR 描述为档案，不另发 issue 评论。

## 红线

- **历史只增不改**：任何一步不得 rebase、不得任何形式强推（`--force` / `--force-with-lease`）；两分支既有提交哈希必须保持不变。
- **building 一律 PR 收口**：不尝试直推（规则必拒）；sim 直接推送。
- **PR 合并方式只用 `--merge`**。
- **快进失败即停**：`--ff-only` 失败必须停下报告，不得改用 reset/强推等手段绕过。
- **不夹带**：临时分支上不得混入同步之外的改动。
