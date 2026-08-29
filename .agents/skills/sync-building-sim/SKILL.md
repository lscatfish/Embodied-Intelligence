---
name: sync-building-sim
description: 同步长期分支 building 与 sim（合并式）：临时分支上把 sim 合入 building（全程唯一冲突解决点），随后两分支各自快进收敛到同一提交并普通推送。历史只增不改，禁止 rebase 与强推。
disable-model-invocation: true
---

# sync-building-sim

协助完成 building ↔ sim 双向同步。调用即视为明确指示：完成同步并推送。单向请求（如"把 sim 同步进 building"）走同一流程——流程总是让两分支收敛到同一提交。

原理：合并提交有两个父提交，把 sim 合入 building 后，sim 旧顶端即合并提交的父提交，可直接快进追上；building 同理。所以全程只有"合并"一步可能冲突，其余都是纯快进——快进失败即说明仓库状态与流程假设不符。

## 前置检查

1. 同步远端，并确认两分支与远端一致：
   ```bash
   git fetch origin --prune
   git -C D:/code/Embodied-Intelligence rev-parse building origin/building sim origin/sim
   ```
   完成判据：两对哈希两两相同。不一致时把对应分支快进到远端（`git -C <worktree> merge --ff-only origin/<分支>`）；无法快进说明存在分叉提交，停下报告。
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

## 同步步骤

`<SYNC>` = `sync/building-sim-YYYYMMDD`（当天日期）。全部命令用 `git -C` 指定 worktree，与会话当前目录无关。

1. **建临时分支**（根 worktree，基于 building）：
   ```bash
   git -C D:/code/Embodied-Intelligence switch -c <SYNC> building
   ```
2. **合并 sim —— 全程唯一可能冲突的一步**：
   ```bash
   git -C D:/code/Embodied-Intelligence merge sim -m "chore(sync): 同步 sim → building（YYYY-MM-DD）"
   ```
   - 有冲突：解决冲突（需要方法论时加载 resolving-merge-conflicts 技能），`git add` 后 `git commit --no-edit` 完成合并提交。
   - 完成判据：合并提交存在，且 `git -C D:/code/Embodied-Intelligence diff sim HEAD --stat` 输出为空（两分支树完全一致）。
3. **验证**：在根 worktree 按变更范围跑测试（默认 `uv run pytest --testmon`）。失败时修复并把修复 amend 进合并提交；无法修复则走放弃路径并报告失败用例。
4. **两分支快进收敛**（两条都必须成功）：
   ```bash
   git -C D:/code/Embodied-Intelligence switch building
   git -C D:/code/Embodied-Intelligence merge --ff-only <SYNC>
   git -C D:/code/Embodied-Intelligence/.agents/worktree/sim merge --ff-only <SYNC>
   ```
   正常情况下两分支都是合并提交的祖先，必然可快进。任何一条失败 = 仓库实际状态与流程假设不符：停止，向用户报告现场状态，等待指示。
5. **推送**：
   ```bash
   git -C D:/code/Embodied-Intelligence push origin building
   git -C D:/code/Embodied-Intelligence/.agents/worktree/sim push origin sim
   ```
6. **收尾**：
   ```bash
   git -C D:/code/Embodied-Intelligence branch -d <SYNC>
   git rev-parse building sim
   ```
   完成判据：building 与 sim 哈希相同，两分支均已推送，临时分支已删除。

## 放弃路径

- 第 2 步冲突想整体放弃（合并提交未生成）：`git merge --abort`，然后 `git switch building`、`git branch -d <SYNC>`。
- 第 3 步验证之后想放弃（building/sim 尚未被触碰）：`git switch building`、`git branch -D <SYNC>`。

## 记录

- 纯同步（无手工冲突解决）不写 devlog；发生手工冲突解决时，把冲突文件与取舍写入当天 devlog。
- 同步事实以合并提交为档案，不另发 issue 评论。

## 红线

- **历史只增不改**：任何一步不得 rebase、不得任何形式强推（`--force` / `--force-with-lease`）；两分支既有提交哈希必须保持不变。
- **快进失败即停**：`--ff-only` 失败必须停下报告，不得改用 reset/强推等手段绕过。
- **不夹带**：临时分支上不得混入同步之外的改动。
