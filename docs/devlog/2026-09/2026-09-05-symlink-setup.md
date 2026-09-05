# 2026-09-05 CLAUDE 指令与 skills 指针改符号链接

## 背景

`CLAUDE.md` / `CLAUDE.local.md` / `.claude/skills` 此前是内容为路径的普通文本指针文件（git 以 `100644` 记录），在 Windows 上不产生真正的读取穿透，对 Claude Code 的指令读取/skills 枚举不生效。本次改为真符号链接。

## 变更

新 worktree `D:/code/Embodied-Intelligence/.agents/worktree/symlink-setup`（分支 `chore/symlink-setup`，基于 building）：

- `CLAUDE.md` → `AGENTS.md`（git 记录为 `120000`）
- `CLAUDE.local.md` → `AGENTS.local.md`：按用户要求直接建在主项目目录 `D:/code/Embodied-Intelligence/`（本地文件，不入库；worktree 内不保留）
- `.claude/skills` → `../.agents/skills`（目录符号链接，git 记录为 `120000`）
- worktree 级 `core.symlinks=true`（经 `extensions.worktreeConfig` 写入 `.git/worktrees/symlink-setup/config.worktree`），主仓库与其他 worktree 配置不受影响

## 测试结果

- `mklink` 创建的三个链接均为真符号链接（`ls -la` 显示 `lrwxrwxrwx`），穿透读取 AGENTS.md / AGENTS.local.md / skills 目录均正常
- `git ls-files --stage` 确认 `CLAUDE.md`、`.claude/skills` 为 `120000`
- 已提交：`3ec29752`

## 遗留/说明

- 符号链接的创建依赖管理员权限（`mklink` 需要），非提权会话下 `ln -s` 会退化为复制，需注意
- 若后续确认符号链接方案可用，可把主 worktree 与既有 worktree 一并迁移，并在 AGENTS.local.md 的建树约定中补充该步骤
