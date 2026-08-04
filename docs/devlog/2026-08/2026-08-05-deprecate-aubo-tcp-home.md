# 2026-08-05 废弃 aubo TCP 的 HOME 命令（issue #238）

## 本次会话

ADR 0003（issue #212）已把复位原点收归 PC 侧 `home` 命名点位，裸 `HOME` 命令路径从 PC 侧下线；当时为守 ADR 0001 协议红线，Lua 脚本与冒烟服务里保留了 HOME 死代码。本次按 issue #238 把两侧残留的 HOME 死码整体清删——协议死命令，Lua 与冒烟同步移除，等价性不破。

## 修改文件

- `src/embodied_agent/robot/lua/robot_tcp_server.aubo`：删 `home_joint` 启动捕获块（`startup_waypoint`/`home_joint`/日志）、`HOME` 命令 handler、`EXPECTED_FIELD_COUNTS.HOME`、`MOTION_GEAR_FIELD_INDEX.HOME`、相关注释。
- `tools/aubo_smoke_server/server.py`：删 `_MOTION_COMMANDS` 的 `HOME`、`_MOTION_ARG_COUNTS` 的 `HOME`、HOME handler。
- `tools/aubo_smoke_server/state.py`：删 `home` 字段与 `go_home()`。
- `tools/aubo_smoke_server/main.py`：`ArmState` 构造去 `home=`；`--pose` help 去"原点"字样。
- `tools/aubo_smoke_server/static/index.html`：删 HOME 快捷按钮与命令下拉项。
- 测试：`test_robot_tcp_server_script.py`（删 HOME 结构断言 + 新增 `test_home_command_and_startup_capture_removed`）、`test_aubo_smoke_server_v2.py`（删 HOME 挡位/复位测试，`TestHomeAndIO`→`TestIO`，新增 `test_home_command_removed` 断言发 HOME 回 `ERROR,UNKNOWN_CMD,HOME`）、`test_e2e_replay.py`/`test_e2e_replay_task1.py`（`ArmState` 去 `home=`，初始位姿保留）。
- 文档：`docs/design/04-robot.md`、`docs/调试指南.md`、`AGENTS.md`、`src/embodied_agent/cli.py`、`src/embodied_agent/debug/arm_routes.py`、`tests/debug/test_arm_routes.py`、`tools/aubo_smoke_server/README.md`（删 HOME 行、"14 条"→"13 条"）。
- ADR：`docs/adr/0003-home-as-waypoint.md` 后果段更新（#238 两侧同步移除）；`docs/adr/0001-replay-hardware-boundary-injection.md` 补注（死命令可从两侧同步移除）。

## 关键决策

- **保留 agent 管理的 home**：`home` 命名点位（`waypoint.py` 的 `DEFAULT_WAYPOINTS`）、`HOME_WAYPOINT`、`RobotService.go_home()`、motion 配置的 home 动作、`/api/debug/arm/home` 全部保留不动。
- **删除非 agent 管理的 home**：Lua `home_joint` 启动捕获与 TCP `HOME` 命令、冒烟服务的 `state.home`/`go_home()` 镜像。
- **ADR 0001 红线不破**：协议红线的目的是"冒烟 = 现场"两侧等价；HOME 已无人调用，Lua 与冒烟同步删即保持等价（ADR 0001 原文"协议演进时两侧需同步"）。
- **启动不变式**：Lua 启动阶段不读取/不改变机械臂位姿，臂停在哪就是哪，直到收到显式运动命令。

## 测试

- Lua 结构：`test_robot_tcp_server_script.py` 断言 HOME/`home_joint`/`startup_waypoint` 已不存在，其余运动命令结构不变。
- 冒烟协议：`test_aubo_smoke_server_v2.py` 发 `HOME` 断言回 `ERROR,UNKNOWN_CMD,HOME`。
- 回归：`test_e2e_replay*.py`、`test_robot_service.py`（`go_home` 走命名点位）、`test_arm_routes.py`（命令终端 HOME 返回 UNKNOWN_CMD）保持绿。

## 发布动作

- **现场机械臂需重新烧录 Lua 脚本**（`robot_tcp_server.aubo`），与仓库保持一致。旧版带 HOME 分支的脚本无害（PC 已不调用），但建议同步更新。
