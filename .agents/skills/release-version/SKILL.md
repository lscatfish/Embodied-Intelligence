---
name: release-version
description: 完成一次从 building 合并到 main 的版本发布：先在 building 上准备发布内容（CHANGELOG/版本/log），随集成 PR 合入 main，再打附注标签并推送。
disable-model-invocation: true
---

# release-version

协助 release owner 完成一次版本发布。调用时可以附带期望的 bump 级别，例如 `/release-version minor` 或 `/release-version patch`。

## 总流程（先准备，再合并，合并后不单独提交）

发布内容（CHANGELOG、版本、log）**必须在 `building` 分支上、开集成 PR 之前**作为单独 commit 准备好，随 building→main 集成 PR 一起合入 `main`。合并后 `main` 直接包含完整发布内容，**不要再另开一个 commit 直接推到 `main`**。合并完成后只需打标签。

流程顺序：前置检查 → 确定 bump → 在 building 上准备内容并提交 → 提交集成 PR → 合并 PR → 打标签推送。

## 前置检查

1. 确认 `main` 与 `building` 均与远端同步：
   ```bash
   git fetch origin
   git status -uno
   ```
   落后或领先时先处理。
2. 确认当前没有未提交改动；如有，询问是否先提交或 stash。
3. **确认 `building` 无未推送的本地 commit**：
   ```bash
   git log origin/building..building --oneline
   ```
   输出必须为空。`gh pr create --head building` 基于**远端** `origin/building`，未推送的本地 commit（含刚提交的发布 commit）不会进入集成 PR——本次发布即因此漏掉 release commit、引发后续撤销重发。有未推送 commit 时先 `git push origin building` 再继续。

## 确定版本号

- 如果用户在调用时给出了具体版本号（如 `v0.6.4`），直接使用。
- 如果用户给出了 bump 级别（`major`/`minor`/`patch`），基于最新 tag 按 SemVer 规则计算版本号。
- 如果都没有给出，基于上一个 Git tag `vX.Y.Z`，列出自最新 tag 以来 `building` 与 `main` 两边的变更摘要，**询问用户想要的版本号**（不要建议级别，让用户直接决定）。

## 在 building 上准备发布内容（合并 PR 之前）

这是发布工作的主体，必须在 `building` 分支、提交集成 PR **之前**完成，作为单独 commit。

1. 读取根目录 `CHANGELOG.md`。
2. 在 `## [Unreleased]` 区块下按类别（Added/Changed/Fixed/Deprecated/Removed/Security）整理本次发布（自上一 tag 起，涵盖 main 侧与 building 侧两边变更）的条目。
3. 将 `## [Unreleased]` 替换为 `## [X.Y.Z] - YYYY-MM-DD`，保留其下内容。
4. 在文件顶部重新插入一个空的 `## [Unreleased]` 区块，包含空白的 `### Added/Changed/Fixed` 模板。
5. 一并整理版本/log 相关文档。
6. 在 `building` 上以单独 commit 提交：
   ```bash
   git add CHANGELOG.md <其他发布文档>
   git commit -m "chore(release): bump version to vX.Y.Z"
   ```

> 关键：此 commit 属于 `building`，将随下方集成 PR 一起进入 `main`，而不是合并后再单独推送。

## 提交 building → main 集成 PR

此 PR 已包含上述发布准备的 commit。

1. **发布范围从上一个 tag 起**：PR 描述以「自上一个 Git tag（如 v0.4.1）之后的完整发布」为组织视角，把 **main 侧已合入的变更**与 **building 侧本次合入的变更**两边都包含进来，链接所有涉及的 issue 和 PR。

2. **技术事实（务必写对，避免误导）**：PR 的 diff 由 Git 基于 merge-base 客观决定 = `main..building`。main 侧早在更早的 PR 合入的变更（如 oww 删除）不会也不需要在本次 diff 里重复出现；把它们并列在 PR 描述里只是体现发布范围，不是本次合并再引入。

3. **对齐 merge 要单独标注，不冒充功能**：如果 building 历史里包含 `Merge branch 'main' into building` 这类仅把 main 的变更（常见是紧急删除）同步进 building 的 merge commit，必须在 PR 描述里单独标注为「对齐 main 的 X，非 building 侧新功能」，绝不能混进功能分组。

4. **Issue 引用与关闭策略**：PR 正文必须完整收录本次发布的 issue，分两类处理：
   - **真正要关闭的（`completed` 且 open）**：一行一个 `Closes #<编号>`，合入 main 后 GitHub 自动关闭。每个 `Closes #<编号>` 独占一行、后面只换行不追加任何内容。只关带 `completed` 标签的 open issue；需保持 open 的（如待现场验证）明确排除；未打 `completed` 标签的一律不关。
   - **窗口内已关闭的（`completed` 且本次发布期间已 closed）**：**必须引用，不重复 Close**。母票下的子票常在开发期被手动或子 PR 关闭（母票靠它们判断完成度），下次发布要一并收进发布记录。单独一节列普通链接（`Reference #602` 或 `#602`）。不要对已关闭 issue 再写 `Closes`——GitHub 的 closing keyword 对已关闭 issue 是 no-op（不会重开、timeline 也不显示），写了没意义。
   - 相关的 PR/issue/commit/tag 等链接都在 PR 描述里列出。

eg. 关闭issue
```
Closes #123
Closes #456
Closes #789
...
```

5. **Issue 收集方法（版本边界过滤）**：口径是「自上一个发布 tag 起的实际 issue 变更」，不要全历史拉取，也不要用日期粒度过滤——上一次集成 PR 会在 tag 合并的同一瞬间把该版所有 issue 批量关闭（时间戳几乎同秒），按 `closed:>=日期` 会把上一版的关闭混进本次。正确做法：用秒级 `closed:>`，边界取上一个发布 tag 时刻 + 60 秒（覆盖上版批量关闭的几秒跨度）。一次跑通：

   ```bash
   # ① 上一个发布 tag（按创建时间最新者）
   LAST_TAG=$(git tag --sort=-creatordate | head -1)
   # ② 边界 = 上版 tag 时刻 + 60s（UTC 秒级）——上版 issue 都在该时刻前后几秒批量关闭
   EPOCH=$(git log -1 --format=%ct "$LAST_TAG")
   BOUNDARY=$(date -u -d "@$((EPOCH+60))" +%Y-%m-%dT%H:%M:%SZ)
   # ③ 本次窗口内已关闭、需引用的（普通链接）
   gh issue list --label completed --state closed --search "closed:>$BOUNDARY" --limit 500 --json number --jq '.[] | "#\(.number)"'
   # ④ 本次真正关闭的（Closes 块）
   gh issue list --label completed --state open --limit 500 --json number --jq '.[] | "Closes #\(.number)"'
   ```

   > 边界核对：`BOUNDARY` 应紧贴上一版最后一批关闭动作。若 ③ 混入了上一版已知 issue（凌晨合并 UTC 跨天等场景），把 `EPOCH+60` 的 60 调大几十秒重跑即可。

6. **创建方式**：创建 PR **前**先确认 `building` 已推送（`git push origin building`，确保发布 commit 在远端），再创建为 draft（`gh pr create --draft --base main --head building`），审阅 body 后再 mark ready。`gh pr create --head` 读的是远端分支，本地未推送的 commit 不会进 PR。

7. **@ 全体成员**：在 PR body 末尾 @ 所有相关协作者或团队（如 `@username1 @username2` 或 `@org/team-name`），确保发布范围与变更摘要被团队充分知悉。

## 合并 PR

1. 审阅 PR body 后由 draft 转 ready。
2. 合并 building→main（`gh pr merge <n> --merge --admin`）。
3. 合并后 `main` 已包含完整发布内容（CHANGELOG/版本/log），**不要再另开 commit 推送 main**。

## 打标签并推送（main 上）

1. 切到 `main` 并同步：
   ```bash
   git checkout main
   git pull origin main
   ```
2. 写一句精炼的 tag message，概述本次发布的最主要变更。
3. 打附注标签：
   ```bash
   git tag -a vX.Y.Z -m "release: vX.Y.Z — <摘要>"
   ```
4. 推送 commit 与标签：
   ```bash
   git push origin main
   git push origin vX.Y.Z
   ```

## hotfix 场景

如果用户说明这是 hotfix 发布：

1. 确认修复已经合入 `main`。
2. bump 级别强制为 `patch`。
3. 发布完成后提醒用户将 hotfix 反向同步回 `building`：
   ```bash
   git checkout building
   git pull origin building
   git cherry-pick <main 上 hotfix 的 commit>
   # 或 git merge main（如果 building 已准备好接收）
   git push origin building
   ```

## 输出

完成后向用户汇报：

- 新版本号
- tag 位置与 message
- CHANGELOG.md 中对应的节
- 是否还有未推送的 commit/tag
- hotfix 时提醒反向同步

## 红线

- **不在合并后单独开 commit 直接推 `main`**：发布内容必须在 `building` 上提前准备、随集成 PR 一起合入 `main`。
- 不在 `building` 或其他分支上打正式版本标签。
- 不修改 `pyproject.toml` 中的版本号（它由 hatch-vcs 从 Git tag 动态读取）。
- 不自动 bump MAJOR，除非用户明确确认。