# 2026-08-19 消除 simulator 全部门面 re-export（issue #530）

分支 `feat/530-eliminate-facades`（基于 sim，基线 1777 passed 16 skipped、ruff 全过），4 个功能提交 + 本日志。前置 #527（子包化）已落地，本票在 #527 建立的过渡态门面基础上做收敛：全删门面、全仓消费迁移模块全路径，使每个符号只有定义模块这一条导入路径。

## 修改文件

- `tests/simulator/` 16 个测试文件（test_world_ops / test_world_model / test_e2e_assembly / test_robot_server / test_renderer / test_layout_store / test_motion_executor / test_panel_app / test_panel_arm / test_panel_layouts / test_panel_mount / test_panel_ux / test_sim_cli / test_vision_server / test_mount_config / test_physics_world）：`from simulator import ...` / 子包门面 import 全部改写为定义模块全路径
- `src/simulator/cli.py`、`src/simulator/runner.py`：`from simulator.web import ...` → `from simulator.web.app import ...`
- `src/simulator/world/world.py`（仅 L46 一行）：`from simulator.physics import ...` → 拆 `from simulator.physics.ticker import PhysicsTicker` + `from simulator.physics.world import ContactReport, PhysicsWorld`
- 9 个 `__init__.py`（根 + config/motion/net/physics/render/store/web/world）：保留模块 docstring，删除全部 re-export import 与 `__all__` 列表
- `src/simulator/AGENTS.md`：四处门面描述更新
- 本日志 `docs/devlog/2026-08/2026-08-19-issue530-eliminate-facades.md`

## 新增/变更功能点

1. **门面全删**：根 `__init__.py`（54 符号）与 8 个子包 `__init__.py` 降为纯 docstring 包声明；`world/__init__.py` docstring 中「概念环全部圈在包内、经方法内延迟导入消解」设计说明保留
2. **消费迁移**：tests/simulator 16 文件按符号→定义模块映射表改写（含 test_mount_config 的 L102/128/256 三处函数内延迟导入）；src 侧 cli/runner/world 三行 import 迁移；import 排序由 ruff I 规则自动归位
3. **文档同步**：AGENTS.md 一句话定位、文件地图、world/renderer 条目中门面表述改纯 docstring 声明

## 测试结果

- 每个 commit 前全量验证：`uv run pytest tests/ -q` 均为 1777 passed, 16 skipped；`uv run ruff check src/ tests/` 全过
- 终验 `rg -n "from simulator import|from simulator\.(config|motion|net|physics|render|store|web|world) import" src/ tests/ tools/ deploy/` 零命中

## 遗留问题 / 下一步

无。
