# ADR 0003：复位原点改走 PC 侧 home 命名点位，HOME 命令路径下线

- **状态**：已接受（#212 修复，分支 fix/reset-home-and-eaibox-dropdown）
- **关联**：issue #212 / spec #219；ADR 0001（硬件接口协议不动）、ADR 0002（可配置行为放 Python 侧）；CONTEXT.md「原点/Home」「复位/Reset」

## 背景

issue #212：操作员触发复位（语音/网页文字/中止）后，机械臂不返回原点，而是停在不可预期的位置。根因在 Lua 侧 `robot_tcp_server.aubo`：`home_joint` 在脚本启动那一刻捕获 `get_current_waypoint().joint`，此后不更新。Python 侧 `RobotClient.go_home()` 只发裸 `HOME` 命令、不传任何坐标。若操作员在加载脚本前把臂停在观测点/上轮终点，那个任意点就成了"Home"。PC 断开重连也不重新捕获。

PC 侧本就存在完整的命名点位机制：`WaypointManager` 持久化 `data/waypoints.json`，`DEFAULT_WAYPOINTS` 含 `"home"`（不可删除，可示教覆盖坐标），`RobotService.goto_waypoint(name)` = 查表 + `move_to(pose)`。调试页 `ArmMovePanel` 已有 jog 到位 -> 存为命名点位的教学 UI。但 `RobotService.go_home()` 绕过点位表，直接发裸 `HOME` 给 Lua--两套"原点"机制并存，且真正用的那套是错的。

测试盲区：`tests/agent/test_aubo_smoke_server_v2.py::test_home_resets_pose` 对冒烟模拟器断言 `state.pose == state.home`，但模拟器的 `home` 是固定 DEFAULT_POSE，不建模真机"启动捕获"语义，因此无法暴露本 bug。

## 决策

**复位原点统一收归 PC 侧 home 命名点位，HOME 命令路径整体下线：**

- `RobotService.go_home()` 改为 `goto_waypoint(HOME_WAYPOINT, speed_gear)`（`HOME_WAYPOINT = "home"`），复用查表 + `move_to` 路径；挡位缺省走 travel。
- `RobotService.reset()` 的回原点改调 `self.go_home(...)`（原来直接 `self._client.go_home(...)`）。
- 移除 `RobotClient.go_home()`（向 Lua 发裸 `HOME` 的方法）。
- 移除调试命令终端 `_dispatch_command` 的 `HOME` 分支（`/arm/command` 收 "HOME" 返回 `ERROR,UNKNOWN_CMD,HOME`）。
- 移除调试页 `ArmMovePanel` 的 `HOME` 快捷按钮。
- 保留 `/api/debug/arm/home` 端点（语义=回 PC 侧 home 点位，经服务方法走 `move_to`，不再发裸 HOME）。
- Lua 侧 `HOME` 分支不动（ADR 0001 红线），仅不再被 PC 调用（该保留由 issue #238 撤销，后随冒烟服务两侧同步移除，见后果段）。

## 理由

1. **架构红线不破（ADR 0001）**：硬件接口协议（aubo TCP 命令集）保持不变。PC 改用既有 `MOVEJ` 命令（带显式位姿）替代 `HOME`，是使用另一条已存在的命令，不是改协议。Lua `HOME` 分支保留，沦为未用。
2. **可测试、可回归（ADR 0002 同构）**：home 是 Python 侧的命名点位，目标 pose 可在测试中读取/注入（改 waypoints 的 home 坐标，断言 `move_to` 收到对应值）。原先裸 `HOME` 的目标在 Lua 启动时刻决定，测试无法触及。冒烟模拟器的 home 语义盲区随之失效--go_home 不再依赖模拟器 home 字段。
3. **现场可调**：换吸盘/换台面后，操作员 jog 到新原点 -> 存为 "home" 即可，不改 Lua、不重烧。与 ADR 0002 的"运维参数放 Python 侧可配置"一脉相承。
4. **概念统一，消除歧义**：原点此前有歧义（Lua 启动捕获位姿 vs PC 命名点位 vs 注释里的"拍照位"）。统一为 PC 侧 home 命名点位后，CONTEXT.md 给出精确定义。下线 HOME 命令路径避免后人误以为还能向机器人发裸 HOME。
5. **职责分层正确**：原点是任务/运维概念，归 PC 侧业务层；Lua 只负责执行运动指令。

## 后果

**正面：**

- 复位目标从"不可预期的启动位姿"变为"已知、稳定、可示教的 home 点位"，根因消除。
- `go_home` 作为缺失点位回退（`tasks/base.py` 等）的连带改善：回退去往已知 home 点位而非任意启动位姿。
- home 目标 pose 落地为自动化断言（`test_go_home_target_pose_from_home_waypoint` + reset 走 travel 挡位断言）。
- 命令终端 HOME 下线有测试守护（`/arm/command` HOME 返回 UNKNOWN_CMD）。

**代价与遗留：**

- `home` 默认 pose 已改为全零占位（issue #1027）：未示教时 `pose_is_taught` 正确判 False，`goto_waypoint` 未示教守卫（抛「点位 home 未示教」）保证不把占位坐标直发机械臂——「home 必须显式示教」的 precheck 已落地（原「留待后续」项于 2026-09-02 关闭）。存量已示教现场配置零迁移；仅在文件缺失重建时生效。
- Lua `HOME` 分支与冒烟服务的 HOME 处理原保留为未用代码（红线/tools 独立，不动），issue #238 已改为**两侧同步移除**：协议死命令清删，等价性由"Lua 与冒烟同步"保持，不违背 ADR 0001。Lua 变更需现场重新烧录脚本。
- `RobotClient.go_home()` 移除后，客户端层无 `go_home` 残留；服务层 `go_home` 成为复位唯一入口。
