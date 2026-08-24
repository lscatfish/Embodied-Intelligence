# 2026-08-24 .githooks/post-checkout 代码图谱初始化迁移到 codebase-memory-mcp

## 变更内容

- `codegraph` 为已弃用的本机工具，改用 npm 全局安装的 `codebase-memory-mcp`。
- `.githooks/post-checkout`：worktree 自动初始化段由「复制主库 `.codegraph/config.json` + `codegraph init`」改为 `codebase-memory-mcp cli index_repository --repo-path <worktree>`；删除 codegraph 配置复制逻辑（codebase-memory-mcp 不使用 `.codegraph/`）。
- 根 `AGENTS.md` 根目录速查表 `.githooks/` 行同步更新描述。

## 测试结果

- 本仓库真实冒烟：`git worktree add -b test-cbm-hook ... building` 完整跑通——LFS 段正常，`codebase-memory-mcp cli index_repository` 输出 13,885 节点 / 57,024 边（status: indexed），exit 0。
- 未安装保护：保留 `command -v codebase-memory-mcp` 检测，缺失时警告并跳过，不影响 worktree 创建。
- 测试 worktree、分支及临时索引项目已清理。

## 追加：worktree 删除时自动清理索引

- Git 对 `worktree remove` 无 hook 可挂，新增 `.githooks/worktree-remove.sh`：先 `git worktree remove`（支持透传 `--force`），成功后从 `codebase-memory-mcp cli list_projects` 按 `root_path` 反查项目名并 `delete_project`（名称含路径编码规则，不可自行拼造）；未安装 codebase-memory-mcp 时警告跳过。
- 本机已配 alias：`git config alias.wrm '!bash "$(git rev-parse --show-toplevel)/.githooks/worktree-remove.sh"'`（repo-local，新机器需重配，命令写入根 AGENTS.md 与 AGENTS.local.md）。
- 实测：临时 worktree 经脚本删除（含 `--force`），`list_projects` 确认索引项目同步消失，exit 0。

## 遗留问题

- `AGENTS.local.md`（个人本地配置，不入库）中 worktree 约定的 codegraph 提法已同步更新。
- 旧 devlog `2026-08-24-githooks-codegraph.md` 为历史记录，不改写。
