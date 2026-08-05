---
name: release-version
description: 在 main 分支上完成一次正式版本发布：决定 bump 级别、更新 CHANGELOG、打附注标签并推送。
disable-model-invocation: true
---

# release-version

协助 release owner 完成一次从 `building` 合并后的 `main` 版本发布。调用时可以附带期望的 bump 级别，例如 `/release-version minor` 或 `/release-version patch`。

## 提交 building → main 集成 PR

当 building 集成线积累到一定阶段，需要把已合入验收的独立工作带到 main 时，提交 building→main 的集成 PR。

1. **发布范围从上一个 tag 起**：PR 描述以「自上一个 Git tag（如 v0.4.1）之后的完整发布」为组织视角，把 **main 侧已合入的变更**与 **building 侧本次合入的变更**两边都包含进来，链接所有涉及的 issue 和 PR。

2. **技术事实（务必写对，避免误导）**：PR 的 diff 由 Git 基于 merge-base 客观决定 = `main..building`。main 侧早在更早的 PR 合入的变更（如 oww 删除）不会也不需要在本次 diff 里重复出现；把它们并列在 PR 描述里只是体现发布范围，不是本次合并再引入。

3. **对齐 merge 要单独标注，不冒充功能**：如果 building 历史里包含 `Merge branch 'main' into building` 这类仅把 main 的变更（常见是紧急删除）同步进 building 的 merge commit，必须在 PR 描述里单独标注为「对齐 main 的 X，非 building 侧新功能」，绝不能混进功能分组。

4. **Closes 策略**：列出本发布范围内解决的、仍处于 open 状态的 issue 全部 Closes（含早期在 main 已合入但 issue 未关的）。已 closed 的不必重复。

5. **创建方式**：新提交的集成 PR 默认先创建为 draft（`gh pr create --draft --base main --head building`），便于审阅 body 后再 mark ready。

## 前置检查

1. 确认当前分支是 `main`：
   ```bash
   git branch --show-current
   ```
   如果不是，提示用户先切换或合并。
2. 确认 `main` 与远端同步：
   ```bash
   git fetch origin
   git status -uno
   ```
   如果本地落后或领先，先让用户处理。
3. 确认当前没有未提交改动；如有，询问是否先提交或 stash。

## 确定 bump 级别

- 如果用户在调用时给出了级别（`major`/`minor`/`patch`），直接使用。
- 如果没有给出，列出自最新 tag 以来合并到 `main` 的 PR，询问用户按这批 PR 的最大变更级别选择。
- 计算新版本号：基于最新 Git tag `vX.Y.Z` 按 SemVer 规则 bump。

## 更新 CHANGELOG.md

1. 读取根目录 `CHANGELOG.md`。
2. 在 `## [Unreleased]` 区块下按类别（Added/Changed/Fixed/Deprecated/Removed/Security）整理本次要发布的条目。
3. 将 `## [Unreleased]` 替换为 `## [X.Y.Z] - YYYY-MM-DD`，保留其下内容。
4. 在文件顶部重新插入一个空的 `## [Unreleased]` 区块，包含空白的 `### Added/Changed/Fixed` 模板。
5. `git add CHANGELOG.md` 并提交：
   ```bash
   git commit -m "chore(release): bump version to vX.Y.Z"
   ```

## 打标签并推送

1. 写一句精炼的 tag message，概述本次发布的最主要变更。
2. 打附注标签：
   ```bash
   git tag -a vX.Y.Z -m "release: vX.Y.Z — <摘要>"
   ```
3. 推送 commit 与标签：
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

- 不在 `building` 或其他分支上打正式版本标签。
- 不修改 `pyproject.toml` 中的版本号（它由 hatch-vcs 从 Git tag 动态读取）。
- 不自动 bump MAJOR  unless 用户明确确认。
