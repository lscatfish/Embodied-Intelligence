# 2026-08-17 移除旧入口 embodied-agent sim（issue #453）

## 背景

#449（ADR 0017）为 sim 建立独立启动入口 `embodied-sim`（`simulator.cli:main`，注册于 pyproject `[project.scripts]`），旧入口 `embodied-agent sim` 本轮保留为薄转发（delegate 到 `simulator.cli`）并打印 deprecation 提示，移除追踪 issue #453。本会话执行该移除：删除 `src/embodied_agent/cli.py` 中的 sim 子命令及转发逻辑，`embodied-agent sim` 不再可用。

## 方案

纯删除：薄转发命令本身即本次要移除的全部内容（#449 已将端口/image_dir 默认值迁到 `SimSettings`、日志改 stdlib，无残留业务逻辑留在 `embodied_agent` 侧）。同步清理仅剩的两处实时文档引用与薄转发测试。

## 修改文件

- `src/embodied_agent/cli.py`：删除 sim 子命令（`@cli.command()` + 参数 + `sim()` 薄转发到 `simulator.cli` + deprecation 提示），只留 `if __name__ == "__main__": cli()`
- `tests_simulator/test_sim_cli.py`：删除 `test_old_entry_forwards_with_deprecation` 测试与 `agent_cli` 导入；模块 docstring 移除"旧入口薄转发"描述
- `src/simulator/AGENTS.md`：文件地图 `cli.py` 条目"参数与原 `embodied-agent sim` 子命令一致"改为"参数见下方「一键启动」"；一键启动清单删除"旧入口保留薄转发"一行
- `src/simulator/README.md`：CLI 参数表下方删除"> 旧入口 `embodied-agent sim` 保留为薄转发并打印弃用提示（移除追踪 issue #453）"引用块

## 功能点

- `src/embodied_agent/cli.py` 无 sim 命令；`embodied-agent sim` 报 `No such command 'sim'`（验收达成）
- 独立入口 `embodied-sim` 不受影响（`--help` 正常，参数全量在列）
- 历史文档（`docs/adr/0017-robot-protocol-base.md`、`docs/devlog/`）中的 `embodied-agent sim` 引用为当时记录，保持原样不改（沿用 #452 惯例）

## 测试结果

- `uv run pytest tests_simulator/ -q`：**72 passed**（含 `test_sim_cli.py` 全部 5 项：4 个 CLI 解析 + 1 个 runner 集成）
- `uv run pytest tests/cli/ -q`：**5 passed**（直接消费 `embodied_agent.cli` 的既有测试不受影响）
- `uv run ruff check src/embodied_agent/cli.py tests_simulator/test_sim_cli.py`：全部通过
- 手动冒烟：`uv run embodied-agent sim --help` → `Error: No such command 'sim'`（exit 1）；`uv run embodied-sim --help` → 正常列出全部参数

## 遗留问题或下一步计划

- 全仓库实时文档/测试已无 `embodied-agent sim` 残留引用（仅历史 ADR/devlog 保留当时记录）
- PR 合入 `sim` 后为 issue #453 添加 `completed` 标签（按 issue-tracker 约定，issue 不关闭，合入 `main` 时再关闭）
