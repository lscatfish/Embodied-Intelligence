# 2026-08-17 实施 #448 中立底座 + #449 sim 独立入口

## 修改文件

**#448 中立协议底座包 robot_protocol（ADR 0017）**
- 新增 `src/robot_protocol/__init__.py`、`pose.py`（RobotPose + 完整四元数/RPY 数学原语）、`speed.py`（SpeedGear / normalize_speed_gear / PickPlaceSpeeds）
- `src/embodied_agent/robot/pose.py`：重写为任务域内容（PickTarget + 框角/方块数学），协议原语删除（归置见 #452）
- 删除 `src/embodied_agent/robot/speed.py`
- `pyproject.toml`：wheel packages 加入 `src/robot_protocol`
- 全量 import 迁移（src/tests/tools/tests_simulator 共 80+ 文件改指向底座）
- `tests_simulator/`：#439 两处机械适配（移除已删 CoordinateTransform、load_all 改传 catalog 实参）

**#449 sim 独立启动入口**
- 新增 `src/simulator/settings.py`（SimSettings(BaseSettings)，.env 实时加载 + 常量单点定义）
- 新增 `src/simulator/cli.py`（`embodied-sim` 独立入口，stdlib 日志）
- `src/simulator/runner.py`：摘 get_logger 改 stdlib logging；签名默认值引用 settings 常量
- `src/embodied_agent/cli.py`：sim 子命令改为薄转发 + deprecation 提示（移除见 #453）
- `pyproject.toml`：[project.scripts] 注册 `embodied-sim`
- `tests_simulator/test_sim_cli.py`：改测 `simulator.cli`，补 .env 默认值/显式优先/薄转发冒烟
- 文档同步：根 `AGENTS.md`（模块表加 robot_protocol、simulator 行改写、src/ 速查）、`src/simulator/AGENTS.md`、`src/simulator/README.md`、`src/embodied_agent/robot/AGENTS.md`

## 测试结果

- `tests/` 全量：1512 passed, 10 skipped
- `tests_simulator/` 全量：72 passed
- ruff check / format：全绿
- CLI 冒烟：`uv run embodied-sim --help` 与 `uv run embodied-agent sim --help`（薄转发）均正常

## 遗留 / 下一步

- #452：`PickTarget` 与任务域数学从 `robot/pose.py` 归置独立模块
- #453：移除旧入口 `embodied-agent sim`
- sim 分支 sync building 后切 import 到底座（后话）
