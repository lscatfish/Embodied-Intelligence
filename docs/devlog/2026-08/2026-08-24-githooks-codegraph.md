# 2026-08-24 随仓库 git hooks：.githooks（LFS + 新建 worktree 自动 codegraph init）

## 新增/变更

- 新增 `.githooks/`（提交进版本库）：`post-checkout`（Git LFS 集成 + 新建 worktree 检测 + 自动 `codegraph init`）、`pre-push`（Git LFS 集成）
- `.gitattributes` 增 `.githooks/* text eol=lf`，保证 hook 文件在各平台 checkout 后保持 LF（无扩展名文件否则会按平台默认换行）
- 根 `AGENTS.md` 同步：目录速查表登记 `.githooks/` 一行、开发命令区增启用命令 `git config core.hooksPath .githooks`
- 本机启用 `core.hooksPath`（配置来源 `file:.git/config`，仓库级非全局），删除停用的旧 `.git/hooks/` 三支（LFS 集成 + 已卸载的 Qoder AI 追踪钩子）
- 追加：新建 worktree 时先行复制主库 `.codegraph/config.json`（若存在）再 `codegraph init`，保证新树与主库存同一套 codegraph 配置

## 检测逻辑

新建 worktree 识别：`post-checkout` 第三个参数为 1（分支式）且旧 HEAD 为全零（新 gitdir）+ `git rev-parse --git-dir` ≠ `--git-common-dir`（linked worktree，排除 clone/checkout --orphan）。普通 `git checkout`、`git clone`、`git worktree add --no-checkout` 均不触发。

## 测试结果

- 临时仓库功能验证（git 2.55.0.windows.4）：
  - codegraph 缺失（受限 PATH）→ 打印警告并跳过，worktree 创建成功（exit 0）
  - codegraph 存在 → 真实执行 `codegraph init`，cwd 即新 worktree 根目录（exit 0）
- 本仓库真实冒烟：`git worktree add`（/tmp 测试 worktree）完整跑通——LFS smudge + codegraph 索引 518 文件 / 12,798 节点 / 39,569 边（4.6s），exit 0，测试 worktree 已清理
- 配置复制验证（临时仓库）：主库有 config → 新 worktree 已复制；主库无 config → 不复制不报错（出现 `.codegraph/` 目录是 codegraph init 自身创建索引库的正常行为）

## 遗留/下一步

- 分支 `feat/githooks-codegraph`，PR 到 building（用户自行提交）
- 新 clone / 新机器需执行 `git config core.hooksPath .githooks`（已登记到 AGENTS.md 开发命令区）
- 以后勿再依赖 `git lfs install` 重建钩子（hooksPath 模式下写入 `.git/hooks/` 不生效），LFS 段维护以 `.githooks/` 为准