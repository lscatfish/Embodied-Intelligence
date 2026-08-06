# robot_replay — 机器人运动命令序列回放工具

## 创建时间
2026-08-06

## 功能
把 `tests/data/<pack>_<task>/timeline.json` 记录的真实运行机械臂命令序列，
按时间顺序经 TCP 8888 发给虚拟机上运行的 `robot_tcp_server.aubo`
（Lua 服务端，机器人做服务端、本工具做客户端），在无真机的虚拟机上
复现、验证 Lua 端对坐标命令的消费。

- 纯 stdlib 单文件实现，不 import `src/`，不引入项目依赖。
- 默认 **dry-run 只打印**命令序列；`--send` 联网发送，逐条等待 OK。
- 支持按时间线原始间隔实时步进（默认）或 `--delay` 固定间隔发送。

## 命令重建规则
与 `RobotService` 的取景/动作逻辑一致（协议依据 `src/embodied_agent/robot/client.py`
与 `robot_tcp_server.aubo`）：

| timeline 事件 | 重建的 wire 命令 | 说明 |
|---|---|---|
| `goto_waypoint` | `MOVEJ` | 关节插值，挡位取 movej 事件（FAST） |
| `go_home` | `MOVEJ home` | 实测日志未记其 movej 子事件，在此补发 |
| `movej` | `MOVEJ` | 位姿就近匹配 waypoints 取全精度 |
| `movel` | `MOVEL` | pick/place hover，挡位 MEDIUM |
| `descend` / `ascend` | `DESCEND` / `ASCEND` | 挡位 SLOW / MEDIUM |
| `grip` / `release` | `GRIP` / `RELEASE` | 吸盘 |
| `light_on` / `light_off` | `LIGHT_ON` / `LIGHT_OFF` | 拍照段光源 |

- movel 日志只记位置（4 位小数）与挡位，不记四元数；姿态按"当前区域最近的观测位
  姿态"重建（pick→源区 `source_area_obs`，place→目标区 `target_area_obs`）。
- movej 位姿优先就近匹配 `timeline.waypoints` 取全精度（6 位小数），
  无匹配退回日志 4 位小数。

## 用法
```bash
# 任务一（pack2_task1）：只打印命令序列
python tools/robot_replay/main.py tests/data/pack2_task1/timeline.json

# 任务二（pack4_task2）：只打印命令序列
python tools/robot_replay/main.py tests/data/pack4_task2/timeline.json

# 联网发送到虚拟机上运行的 Lua 服务端（虚拟机 IP，默认 127.0.0.1:8888）
python tools/robot_replay/main.py tests/data/pack4_task2/timeline.json --send --host <VM_IP>

# 固定命令间隔发送（如 2 秒一条，便于观察）
python tools/robot_replay/main.py tests/data/pack4_task2/timeline.json --send --delay 2
```

## 作者
lscatfish
