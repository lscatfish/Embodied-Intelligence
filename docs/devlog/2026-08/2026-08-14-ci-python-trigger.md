# 2026-08-14 收窄 CI Python 触发路径

## 修改文件

- `.github/workflows/ci.yml`

## 变更功能点

CI 的 `changes` job 原先对任何非前端/非文档/非 CI 文件的变更都兜底触发 Python job，导致修改 `.gitignore`、数据文件、脚本等也会跑完整 Python 检查。

现将 Python 触发条件收窄为：

- `src/**/*.py` 或 `tests/**/*.py` 变更
- `pyproject.toml` 或 `uv.lock` 变更（依赖/工具链/规则调整）
- `.github/workflows/ci.yml` 自身变更

其余如 `.gitignore`、数据文件、普通脚本等不再触发 Python CI。

## 测试结果

未运行代码级测试；CI 配置变更需合入 building 分支后通过下一次 PR 由 GitHub Actions 验证。

## 遗留问题/下一步

- 观察后续 PR 中路径过滤是否按预期生效，特别是 `src/**/*.py` 在 bash `case` 模式中的匹配行为。
- 若发现 lint 规则或依赖调整后漏跑，再考虑把 `ruff.toml`、`setup.cfg` 等配置文件加入触发列表。
