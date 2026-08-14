# 2026-08-14 simulator 提升为与 agent 并列的顶层包

## 背景与搬迁原因

`simulator`（仿真世界模型/渲染器/仿真 TCP 服务/Web 面板，sim 分支全量仿真部件）
原本是 `embodied_agent` 的子模块（`src/embodied_agent/simulator/`），import 路径为
`embodied_agent.simulator.*`。simulator 在定位上是与 agent 编排并列的独立部件
（不依赖 agent 任务对象，只复用 robot/vision/logging 等公共能力），包在
`embodied_agent` 之下是层级误放。本次将其提升为与 `embodied_agent` 并列的顶层包
`src/simulator/`，import 路径改为 `simulator.*`。

## 修改文件

- 目录搬迁：`git mv src/embodied_agent/simulator src/simulator`（保留历史）
- 包名替换 `embodied_agent.simulator.` → `simulator.`（仅 simulator 自引用）：
  - `src/simulator/*.py`（含 `web/`）全部自引用
  - `src/embodied_agent/cli.py`：`sim` 命令两处 import 改 `simulator.runner` /
    `simulator.web`
  - `tests_simulator/*.py`：`embodied_agent.simulator.*` 全改 `simulator.*`；
    对 `embodied_agent.robot/vision/calibration/transform/config/cli` 的引用保持不变
- `pyproject.toml`：`[tool.hatch.build.targets.wheel] packages` 增补
  `"src/simulator"`
- `.gitignore`：vendor 路径改为 `src/simulator/web/static/vendor/`
- 文档同步：
  - 根 `AGENTS.md`：架构概览模块表 simulator 行从 embodied_agent 子模块组摘出，
    以 `src/simulator/` 并列顶层包身份置于表首，链接改 `src/simulator/AGENTS.md`；
    根目录速查 `tests_simulator/` 行链接同步改
  - `src/embodied_agent/AGENTS.md`：删除 `simulator/` 子模块行
  - `tests_simulator/README.md`：路径改 `src/simulator/`
  - `src/simulator/web/README.md`：vendor 路径改 `src/simulator/web/static/vendor/`
  - `src/simulator/AGENTS.md`：检查无 `src/embodied_agent/simulator` /
    `embodied_agent.simulator` 残留，无需改动

## 保持不变的引用

- `src/simulator/` 内对 `embodied_agent.robot.pose` / `embodied_agent.robot.speed` /
  `embodied_agent.logging_utils` 等公共能力 import 一律不动
- 测试对 `embodied_agent.robot/vision/calibration/transform/config/cli` 引用不动

## 测试结果

- `uv run pytest tests_simulator/ -v`：全部通过（含端到端装配联调三件套）
- `uv run ruff check src/embodied_agent/cli.py src/simulator/ tests_simulator/`：通过
- `uv run ruff format ...`：无改动（或已格式化）
- `uv run embodied-agent sim --help`：import 成功，命令正常
- `grep -rn "embodied_agent.simulator" src/ tests_simulator/`：零残留

## 遗留问题

- 无。后续 simulator 相关开发直接落 `src/simulator/`，import 一律 `simulator.*`；
  vendor three.js 获取路径见 `src/simulator/web/README.md`（现场无网按 README 放置）
