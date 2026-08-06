# 2026-08-06 仿真复现工具 robot_replay

## 目标
在无真机的虚拟机上复现机械臂运动命令序列：把 `tests/data/packN_taskM/timeline.json`
记录的真实运行命令序列，经 TCP 8888 重放给虚拟机上运行的 Lua 服务端
`robot_tcp_server.aubo`（机器人做服务端、PC 做客户端）。

## 新增文件
- `tools/robot_replay/main.py` — 命令序列重建 + TCP 回放（纯 stdlib，不 import src/）
- `tools/robot_replay/README.md` — 工具说明与用法
- `tools/robot_replay/__init__.py` — 包初始化

## 变更文件
- `tools/README.md` — 工具列表新增 `robot_replay/` 一行

## 功能点
- 解析 timeline.json 事件流，提取机械臂 wire 命令序列。
- 命令重建规则（与 RobotService 一致）：
  - `goto_waypoint` → `MOVEJ`（挡位 FAST，位姿就近匹配 waypoints 取全精度 6 位小数）
  - `go_home` → `MOVEJ home`（实测日志未记其 movej 子事件，在此补发）
  - `movel` → `MOVEL`（pick/place hover，姿态按区域观测位重建：pick→源区、place→目标区）
  - `descend`/`ascend` → `DESCEND`/`ASCEND`（挡位 SLOW/MEDIUM）
  - `grip`/`release` → `GRIP`/`RELEASE`
  - `light_on`/`light_off` → `LIGHT_ON`/`LIGHT_OFF`
- 默认 dry-run 只打印；`--send` 联网发送、逐条等待 OK；`--delay` 固定间隔。

## 验证结果
- `pack2_task1`（任务一）：4 条命令
  `MOVEJ scene_obs(FAST)` → `LIGHT_ON` → `LIGHT_OFF` → `MOVEJ home(FAST)` ✓
- `pack4_task2`（任务二）：132 条命令
  （58 MOVEJ + 12 MOVEL + 12 DESCEND + 12 ASCEND + 6 GRIP + 6 RELEASE + 26 灯光）
  抽查抓放段：`MOVEL → DESCEND 0.053 SLOW → GRIP → ASCEND 0.053 MEDIUM`，
  挡位与顺序全部正确，MOVEL 姿态归属（pick→源区 / place→目标区）正确 ✓
- `python -m py_compile` 通过；`uv run ruff` 因本机镜像 `pygments` 下载失败未跑通（环境问题，非脚本问题）。

## 遗留问题 / 下一步
- 未在虚拟机 Lua 服务端上做真实 `--send` 联调（本机无 Lua 服务端运行），
  需用户在自己的虚拟机上启动 `robot_tcp_server.aubo` 后实测。
- movel/descend/ascend 日志仅 4 位小数坐标，姿态为区域观测位重建（源/目标区
  四元数几乎一致）；如需逐点精确四元数需原始 wire 日志。
