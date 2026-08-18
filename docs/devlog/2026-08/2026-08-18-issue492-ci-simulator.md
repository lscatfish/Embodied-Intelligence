# 2026-08-18 issue #492：CI 覆盖仿真测试（sim 触发 + tests_simulator + panel node 单测）

## 背景

`.github/workflows/ci.yml` 此前只覆盖 Agent 侧：变更检测只认 `src/**/*.py|tests/**/*.py`，
`tests_simulator/`、sim 面板静态前端（app.js/panel_logic.js）变更不触发任何检查；
仿真测试与面板 node 单测完全不在 CI。#480/#457/#469 批次后 sim 侧已有 164 pytest +
24 node 测试，本票补上 CI 缺口。

## 修改文件

- `.github/workflows/ci.yml`（唯一代码改动）

## 功能点（已拍板设计，grilling 定稿）

1. **触发分支加 `sim`**：仿真票 PR 直接 base sim（不经 building），本批起 sim PR 有 CI 门禁。
2. **变更检测加 sim / panel_node 输出 + 路径规则扩充**：
   - `src/simulator/**`、`src/robot_protocol/**`、`tests_simulator/**/*.py` → sim（新类别）；
   - `src/simulator/web/static/*`、`tests_simulator/panel_js/*` → panel_node（新类别）；
   - `simulator.yaml` → sim（影响仿真行为）；
   - `pyproject.toml`/`uv.lock` → python + sim（依赖变更两路都跑）；
   - 工作流自身变更 → python + frontend + sim + panel_node 全跑。
3. **仿真测试独立 sim job**（二轮定稿，用户拍板）：仅 sim 相关 py 变更才跑（Agent 侧
   tests/ 变更不触发）；ruff check/format 范围 = `src/simulator/ src/robot_protocol/
   tests_simulator/`；`uv run pytest tests_simulator/ -n 4 -v`（并行 4 worker，本地已
   验证 164 测试 -n 4 全绿 ~10s）。python job 缩回 Agent 侧（src/ tests/）。
4. **新建 panel_node job**：`tests_simulator/panel_js/` / sim 面板静态前端变更触发；
   setup-node 22 + `node --test "tests_simulator/panel_js/*.test.mjs"`（无 npm 依赖，
   无需 npm ci；static/package.json 声明 type:module 使 .js 按 ESM 解析）。

## 验证

- YAML 语法经 PyYAML 解析通过（jobs: changes/python/sim/frontend/panel_node）；
- 变更检测 shell 分类逻辑本地模拟 10 种场景（sim src / sim 面板 / robot_protocol /
  tests_simulator / agent src / agent tests / gui 前端 / pyproject / simulator.yaml /
  纯 docs）全部归类正确；
- `ruff check src/simulator/ src/robot_protocol/ tests_simulator/` 现状干净；
- `uv run pytest tests_simulator/ -n 4` 本地 164 passed（10.46s）——并行安全；
- GitHub 端实际触发行为随本票的施工 PR 自然验证（本 PR 改了 ci.yml → 全量跑）。

## 测试结果

- 本地：YAML OK、分类逻辑 9/9、ruff 干净；
- 待 CI 自验（本 PR 即触发全量）。

## 遗留 / 下一步

- 无。后续 sim 票 PR 自动带 CI 门禁。
