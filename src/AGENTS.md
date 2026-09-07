# src/ — 源码顶层包索引

`src/` 下三大顶层包：`embodied_agent/`（Agent 主控，hatchling 构建，入口 `embodied_agent:cli`）、`robot_protocol/`（中立协议底座）、`simulator/`（仿真世界）。

| 包 | 定位 | 文档 |
| ------ | ------ | ------ |
| `embodied_agent/` | Agent 主控：顶层骨架（cli/config/health/net 等）+ 11 个子模块（8 个有独立 AGENTS.md） | [AGENTS.md](embodied_agent/AGENTS.md)（含子模块索引） |
| `robot_protocol/` | 中立协议底座（ADR 0017）：线路协议原语（`pose.py` `RobotPose` 与姿态数学、`speed.py` `SpeedGear`、`limits.py`）与共享数学/词汇表（`colors.py`（九色 ZH↔EN + 托盘/方块分域色表，#1812）、`block_specs.py`（方块顶面边长唯一实现）、`workspace_keys.py`、`placement_math.py`、`compensation_math.py`、`waypoint_names.py`）；纯值/纯数学/常量、无 I/O | — |
| `simulator/` | 仿真世界模型、渲染器、仿真 TCP 服务与一键启动 | [AGENTS.md](simulator/AGENTS.md) |

- OptiX 生产渲染内核不在 `src/`：sidecar wheel 位于仓库根 `native/simulator_optix/`（#924/ADR 0025），主包经可选 extra `optix` 接入、运行期探测 import；见 [../native/AGENTS.md](../native/AGENTS.md)。
