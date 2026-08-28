# 2026-08-28 ruff exclude 根锚定，恢复 tests/embodied_agent/deploy/ 覆盖

## 变更

- `pyproject.toml`：`[tool.ruff] exclude` 由 `["deploy", "hardware_refs"]` 改为 `["/deploy", "hardware_refs"]`，根锚定只排除仓库根 `deploy/` 部署目录；注释同步说明新语义（#939）。
- 对长期被误排除的 `tests/embodied_agent/deploy/` 清理存量：`test_eai_box_env.py` 重新格式化（折叠超长 include_router 调用行）；`test_eai_deploy.py` import 排序修复（I001）。

## 验证

- `uv run ruff format --check tests/embodied_agent/deploy/`：5 文件全部已格式化
- `uv run ruff check src/ tests/`：All checks passed
- `ruff check tests/ --show-files`：`tests/embodied_agent/deploy/` 5 个文件进入默认扫描，证明 `/deploy` 根锚定生效

## 遗留

无。`hardware_refs/` 保持根目录排除（仓库根仅此一处），不存在同名嵌套目录风险。