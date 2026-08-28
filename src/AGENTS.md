# src/ — 源码顶层包索引

`src/` 下三大顶层包：`embodied_agent/`（Agent 主控，hatchling 构建，入口 `embodied_agent:cli`）、`robot_protocol/`（中立协议底座）、`simulator/`（仿真世界）。

> OptiX 生产渲染内核不在 `src/`：sidecar wheel 位于仓库根 `native/simulator_optix/`（#924/ADR 0025），主包经可选 extra `optix` 接入、运行期探测 import；见 [../native/AGENTS.md](../native/AGENTS.md)。

> **⚠️【强制】模块文档先行**：进入任何包目录改代码前，必须先读该目录的 `AGENTS.md`。

| 包 | 定位 | 文档 |
| ------ | ------ | ------ |
| `embodied_agent/` | Agent 主控：顶层骨架（cli/config/health/net 等）+ 8 个子模块 | [AGENTS.md](embodied_agent/AGENTS.md)（含子模块索引） |
| `robot_protocol/` | 中立协议底座：线路协议原语（`RobotPose`、姿态数学、`SpeedGear`、`limits.py`）与共享数学/词汇表（`colors`、`workspace_keys`、`placement_math`、`compensation_math`、`waypoint_names`）；纯值/纯数学/常量、无 I/O（ADR 0017） | — |
| `simulator/` | 仿真世界模型、渲染器、仿真 TCP 服务与一键启动 | [AGENTS.md](simulator/AGENTS.md) |
