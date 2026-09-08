# 2026-09-05 符号链接团队化：检出后自动重建钩子

## 背景

`CLAUDE.md` / `.claude/skills` 已作为符号链接（`120000`）合入 building，但 Windows 上 git 检出是否物化为真链接取决于本地 `core.symlinks` 配置（该配置不入库），且创建链接需要开发者模式/提权。结果是：Linux/macOS 自动生效，Windows 上别人 clone 后仍是"内容为目标路径"的指针文件。本会话把"自动重建"机制落到仓库里。

## 变更

新 worktree `.agents/worktree/symlink-auto-repair`（分支 `chore/symlink-auto-repair`，基于 building）：

- 新增 `.githooks/symlink-repair.sh`：`repair_symlinks()` 遍历索引中 `120000` 条目，若工作区是 git 物化的指针文件（内容 == blob 目标）则重建为真符号链接；无权限（非开发者模式）时恢复原文件并告警，不破坏工作区
- `post-checkout` 在 LFS 后接入 `repair_symlinks()`（覆盖 clone/checkout/pull 快进/新建 worktree）
- 新增 `post-merge` 接入同一函数（覆盖 merge/非快进 pull）
- `AGENTS.md` 新环境设置段补充 Windows 前置：开发者模式 → `git config core.symlinks true` → `git checkout -- CLAUDE.md .claude/skills`；根目录速查表 `.githooks/` 描述同步

## 测试结果

- `MSYS=winsymlinks:nativestrict ln -s` 验证可建原生符号链接（文件与目录均自动判定），穿透读取正常
- 在 `symlink-auto-repair` worktree 实测：两个指针文件经 `repair_symlinks()` 重建为真链接，`git status` 干净；重复执行幂等无输出；`sh -n` 语法检查全部通过；`post-merge` 端到端运行 exit=0

## 遗留/说明

- 钩子重建仍需 Windows 开发者模式或提权，权限不足时只能告警并保持指针文件（不会静默破坏）
- 本机 `core.symlinks`（system 级）为 `false`，主项目目录与既有 worktree 若要在本地物化真链接，需按 AGENTS.md 新环境设置手动执行一次
