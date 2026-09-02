# 2026-09-02 退役 codebase-memory-mcp（代码图谱 MCP）

## 决议与范围

- 退役 npm 全局工具 `codebase-memory-mcp`（issue #1305），仓库侧 + 环境侧一次到位，纯减负、不引入替代工具。
- 四个决策点：整体退役 `worktree-remove.sh`（`git wrm` 回归原生 `git worktree remove`）；删除本项目对该 MCP 的全部引用（含钩子建子项目索引机制）；退役前盘点并 `delete_project` 清理存量索引；不需要轻量替代。

## 变更内容

**仓库内（本票 PR 合入 building）**
- `.githooks/post-checkout`：删除 codebase-memory-mcp 索引段（`index_repository` 调用及其未安装保护），worktree 自动初始化只保留 uv 环境同步；段注释「uv 依赖同步 + 代码图谱」改为「uv 依赖同步」。
- `.githooks/worktree-remove.sh`：整体删除（其唯一职责是删树后清索引，退役后退化为 `git worktree remove` 薄封装）。
- 根 `AGENTS.md` 根目录速查表 `.githooks/` 行：去掉「建代码图谱索引」与 `worktree-remove.sh`（含 `git wrm` alias 建议）。
- 历史记录不改写：`CHANGELOG.md`、`docs/devlog/2026-08/2026-08-24-githooks-codebase-memory.md`、归档文档。

**本地/环境侧（不入库，随本票一并执行）**
- `AGENTS.local.md` worktree 约定：建树描述去掉自动建索引；删除 npm 全局安装要求与「跳过自动索引」条目；删除改用原生 `git worktree remove`。
- 存量索引：`list_projects` 盘点共 11 个项目（1 主库 + 10 个孤儿 worktree 索引），逐一 `delete_project` 清理。
- `npm uninstall -g codebase-memory-mcp`。
- ZCode CLI `config.json` 的 codebase-memory-mcp MCP server 注册**保留不动**（用户指示 `.zcode/cli/` 禁止修改）。
- `.claude/settings.local.json` 删除失效的 `mcp__codegraph__codegraph_explore` 权限。
- 本机 repo-local `git config alias.wrm` 取消（脚本已删）。

## 测试结果

- `.githooks/post-checkout` 语法检查 `sh -n` 通过；uv 段未改动。
- 存量索引盘点：退役前 11 个项目（其中 10 个为孤儿索引——对应 worktree 早已删除但索引残留，佐证索引清理流并不可靠）；清理后 `list_projects` 为空。
- 卸载后 `command -v codebase-memory-mcp` 无输出，确认全局包已移除。

## 遗留问题

- `.zcode/cli/config.json` 仍注册 codebase-memory-mcp MCP server（用户禁止修改该目录），但全局包已卸载——注册命令指向的 `codebase-memory-mcp.cmd` 已不存在，后续新会话加载该 MCP 会失败或跳过；环境侧该注册的移除留给用户手动处理。
- 本会话已加载的 `mcp__codebase-memory-mcp__*` 工具在当前会话内仍可用（环境侧移除自下一会话生效）。
- 历史遗留的 `.claude/settings.local.json` 等本地文件中的其它失效权限（如旧 codegraph 相关）未逐一排查，仅清理了本票列出的 codegraph 残留。
