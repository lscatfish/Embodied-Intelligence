# 复位原点改走 home 点位 + EAiBox 下拉随网络刷新

关联：spec #219、issue #212 / #158；ADR 0003。

## 修改文件

### #212 复位回原点（commit 1）
- `src/embodied_agent/robot/service.py`：新增 `HOME_WAYPOINT = "home"` 常量；`go_home()` 改为 `goto_waypoint(HOME_WAYPOINT, speed_gear)`；`reset()` 回原点改调 `self.go_home(...)`。
- `src/embodied_agent/robot/client.py`：移除 `RobotClient.go_home()`（发裸 HOME 的方法）。
- `src/embodied_agent/debug/arm_routes.py`：移除 `_dispatch_command` 的 `HOME` 分支（命令终端对 HOME 返回 UNKNOWN_CMD）。
- `src/embodied_agent/gui/frontend/src/components/ArmMovePanel.vue`：移除 HOME 快捷按钮。
- `tests/agent/test_robot_service.py`：`go_home` 相关断言改为 move_to/movej 走 home 点位；新增 `test_go_home_target_pose_from_home_waypoint`（改 home 坐标断言 move_to 收到对应值）。
- `tests/agent/test_robot_client.py`：原 `go_home`/"HOME" 字符串测试改为 grip/movej 等价命令。
- `tests/debug/test_arm_routes.py`：命令终端 HOME 测试改为断言返回 UNKNOWN_CMD。
- `tests/replay/test_e2e_replay_task1.py`：replay 的 `count("HOME")` 断言改为 0 + 最后一条 MOVEJ。
- `docs/adr/0003-home-as-waypoint.md`：新增 ADR。
- `CONTEXT.md`：补「原点/Home」「复位/Reset」术语。

### #158 EAiBox 下拉随网络刷新（commit 2）
- `src/embodied_agent/gui/frontend/src/views/HomeView.vue`：`hostIps` 状态上提，`refreshHostIps()` 方法，mounted 初拉，作为 prop 下发 NetworkPanel/EaiBoxEnvPanel，NetworkPanel 刷新 emit 触发重拉。
- `src/embodied_agent/gui/frontend/src/components/NetworkPanel.vue`：改为纯展示组件，`interfaces` 由 prop 传入，刷新按钮 `emit('refresh')`。
- `src/embodied_agent/gui/frontend/src/components/EaiBoxEnvPanel.vue`：`hostIps` 改由 prop 传入，自动填最优 IP 逻辑移到 `watch.hostIps`（`maybeAutofillHost`，`formLoaded` 守卫避免与 load 竞争）。

## 功能变更
- 复位原点 = PC 侧 home 命名点位，不再发裸 HOME 给机械臂；HOME 命令路径（client 方法 / 命令终端 / 快捷按钮）整体下线。
- 网络刷新后 EAiBox 配置下拉自动出现新 IP，无需重启页面；两个面板共享 HomeView 的同一份 IP 列表。

## 测试结果
- `tests/agent/test_robot_service.py` + `tests/debug/test_arm_routes.py` + `tests/agent/test_robot_client.py`：118 passed。
- `tests/replay/test_e2e_replay_task1.py::test_full_replay_scene_recognition`：passed（HOME==0、末条 MOVEJ）。
- 前端 `npm run build`：通过。
- 全量 pytest + ruff：见 commit 验收。

## 遗留 / 下一步
- `home` 默认 pose 占位，操作员须现场示教；是否加"home 必须显式示教"precheck 待定（ADR 0003 已记）。
- #158 响应式正确性待 Playwright 可视验收（主会话）。
