# 2026-09-18 AUBO 臂侧脚本新增真空保持阀双路 IO 版本

## 背景

现场吸盘工具新增真空保持阀一路工具数字输出 `T_DI/O_00`（与主路 `T_DI/O_01` 并行）：保持阀低电平 = 保持吸气，高电平 = 释放；GRIP/RELEASE 时两路同时切换。

## 变更

- 新增 `src/embodied_agent/robot/lua/robot_tcp_server_hold.aubo`：以 `robot_tcp_server.aubo` 为基底，新增 `SUCTION_HOLD_IO_*` 参数区（`T_DI/O_00`，`GRIP_LEVEL = 0`、`RELEASE_LEVEL = 1`，与主路电平相反）；`GRIP` 分支在置位主路后追加保持阀拉低，`RELEASE` 分支追加保持阀拉高；两路共用原有 `SUCTION_GRIP_DELAY`/`SUCTION_RELEASE_DELAY` 稳定等待。TCP 协议、命令校验、运动到位确认、重连逻辑均不变，`RobotClient` 无需改动。
- `src/embodied_agent/robot/AGENTS.md`：lua/ 索引补充三个脚本的差异说明。
- 新增 `tests/embodied_agent/agent/test_robot_tcp_server_hold_script.py`：锁保持阀参数定义与 GRIP/RELEASE 双路驱动顺序（IO 置位 → delay → OK）。

## 测试结果

- `test_robot_tcp_server_script.py`（标准版回归）+ `test_robot_tcp_server_hold_script.py`：13 passed。

## 遗留

- 现场需按真机电平实测核对 `T_DI/O_00` 有效电平（当前按"低=保持"接线约定，若阀为常闭/常开反逻辑只需对调 `SUCTION_HOLD_GRIP_LEVEL`/`SUCTION_HOLD_RELEASE_LEVEL`）。
- 该脚本为臂侧变体，PC 端仍跑标准 `RobotClient` 协议（GRIP/RELEASE 语义与回执不变）。
