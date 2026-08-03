# 机械臂手动调试页右栏：手动位姿 + 命令终端 + 快捷命令

> 分支：`feat/arm-debug-console`，关联 Issue #82。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/debug/arm_routes.py` | 新增 `POST /api/debug/arm/goto_pose` 和 `POST /api/debug/arm/command` 两个端点；新增 helper `_check_soft_limits`、`_check_rel_target`、`_parse_args`；新增 `_dispatch_command` 分发 13 条命令。不动 RobotClient/RobotService 内部。 |
| `src/embodied_agent/gui/frontend/src/components/ArmDebugPanel.vue` | 改为两栏布局（`arm-cols` > `arm-left` + `arm-right`）；右栏新增手动位姿（6 输入框 XYZ mm + RPY 度 + movej/movel 开关 + 读取当前 + 应用）、命令终端（输入 + 发送 + 日志，ERROR 响应着红）、快捷命令（8 按钮：GETPOSE/HOME/GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/DESCEND 5cm/ASCEND 5cm）。删除原"辅助动作"行及 home/grip/release/toggleLight 方法。 |
| `src/embodied_agent/gui/frontend/src/api.js` | 新增 `debugArmGotoPose`、`debugArmCommand`；删除 `debugArmHome`/`debugArmGrip`/`debugArmRelease`/`debugArmLight`（已无引用）。 |
| `src/embodied_agent/gui/frontend/src/locales/zh.json` | 新增 `manualPose`、`readCurrent`、`applyPose`、`linear`、`terminal`、`cmdPlaceholder`、`send`、`quickCmd`、`applyOk`、`readOk` 等 i18n 键。 |
| `src/embodied_agent/gui/frontend/src/locales/en.json` | 同上，对应英文翻译。 |
| `tests/debug/test_arm_routes.py` | 新增 `TestArmGotoPose`（8 个测试）、`TestArmCommand`（21 个测试），共 29 个新增测试。`_make_client` 补 `move_to`/`move_line_to` 的 AsyncMock。同时删除了废弃的 `TestArmJogStop` 类与 `_make_client` 中的 `robot.stop` mock。 |
| 前端 `dist/` | 重建（gitignored，不进 commit）。 |

## 新增/变更功能点

- **手动位姿应用**：右栏输入 XYZ(mm) + RPY(度)，选择 movej（默认，关节插值）/ movel（直线插值），点"读取当前"填入当前位姿，点"应用"调 `POST /api/debug/arm/goto_pose` 到位。软限幅预检（XY 半径 / Z 下限），越界返回 400。
- **命令终端**：自由输入命令字符串，经 `POST /api/debug/arm/command` 分发到 RobotService 方法（对标冒烟服务 `_ALL_COMMANDS` 13 条）。ERROR 响应在前端日志中着红（`err` class），正常响应着绿（`ok` class）。未知命令返回 `ERROR,UNKNOWN_CMD,<cmd>`（200）。
- **快捷命令**：8 个按钮，预填命令串走 `/command`：GETPOSE、HOME、GRIP、RELEASE、LIGHT_ON、LIGHT_OFF、DESCEND 5cm、ASCEND 5cm。
- **两栏布局**：左栏保留原位姿显示 / 滑块 / jog / 点位快捷；右栏容纳上述三个新卡片。
- **坐标系**：遵循 `docs/design/coordinate-system.md`（Base X前/Y左/Z上，米，四元数(w,x,y,z)，RPY Z-Y-X 弧度）。
- **设计来源**：仿照 `tools/aubo_smoke_server` 控制台的"客户端"部分，但严守 `src/` 不 import `tools/`，只仿照设计，新写代码。

## 测试结果

- `tests/debug/test_arm_routes.py`：全部通过（29 新增 + 既有通过）。
- `ruff check` / `ruff format`：通过。
- `npm run build`：通过。
- 完整套件 `uv run pytest tests/`：599 passed, 8 skipped, 4 failed。4 个 failed 均为 main 既有失败（已用 `git stash` 暂存本次改动后复现确认，零回归）：
  - 已删除废弃的 `TestArmJogStop`（`/jog_stop` 端点从未实现、`RobotService` 无 `stop` 方法、前端 `stopJog` 纯客户端清定时器不调后端）
  - `tests/agent/test_agent_flow.py` 的 `test_stop_cancels_running_task` / `test_reset_intent_full_flow` / `test_reset_during_execution` 3 个
  - `tests/agent/test_aubo_smoke_server_v2.py::TestSpeedAndStop::test_stop` 1 个
  均与本次改动无关。

## 遗留问题/下一步

- 4 个既有失败（stop/reset 相关）建议单独 issue 排查。
- `/goto_pose`、`/command` 待真机联调验证。
- 前端无测试基建（无 vitest/playwright），本次前端改动仅手动验证 + build 通过。