# 2026-08-01 issue #138：五挡速度业务接线

## 背景

PR #136 已在 `RobotClient` / Lua / 冒烟服务端实现 `VERY_SLOW/SLOW/MEDIUM/FAST/VERY_FAST` 五挡速度协议：每条运动命令末尾可携带挡位，缺省 `MEDIUM`。但该能力一直缺少业务调用方——实际运行时所有运动仍走默认 `MEDIUM`，无法按场景调速。issue #138 在五挡协议之上完成业务层接线，把不同动作段映射到可配置挡位，同时保持默认行为与改造前一致。

## 方案决策

- **配置层收口**：在 `AppConfig` 新增 5 个速度挡位字段，全部落在 `to_groups()` 的「运动参数」组，支持 GUI 热更新与 `.env` 持久化。
  - `speed_gear_hover`：抓放接近段
  - `speed_gear_descend`：下降吸/放段（pick/place 共享）
  - `speed_gear_ascend`：抬升段
  - `speed_gear_travel`：空载长距离移动（观察位/回原点/坐标移动）
  - `speed_gear_calibration`：标定扫点/偏移校核移动
- **删除死配置**：移除 `robot_speed_default`、`robot_speed_precise`；原 `set_speed` 机制设的末端速度会被下一条运动命令的挡位倍率覆盖，实际无效。
- **不硬钳制**：挡位字段类型为字符串，取值由 `SpeedGear` 校验；不新增运行时合法性检查，保留与协议一致的非法挡位报错。
- **点动隔离**：`move_rel` / `rotate_rel` 保持 `MEDIUM` 默认，调试页精细点动不受 `travel` 挡位影响。
- **标定慢速**：标定相关移动显式传入 `calibration_gear`（默认 `SLOW`），与任务运行速度解耦。

## 修改文件

- `src/embodied_agent/config.py`
- `src/embodied_agent/robot/service.py`
- `src/embodied_agent/robot/client.py`
- `src/embodied_agent/calibration/homography_sweep.py`
- `src/embodied_agent/calibration/offset.py`
- `src/embodied_agent/gui/routes.py`
- `src/embodied_agent/gui/frontend/src/api.js`
- `src/embodied_agent/gui/frontend/src/components/ArmMovePanel.vue`
- `src/embodied_agent/gui/frontend/src/components/ConfigPanel.vue`
- `docs/design/01-config.md`
- `docs/design/04-robot.md`
- `docs/启动指南.md`
- `docs/调试指南.md`

## 功能变更

- `AppConfig` 新增 `speed_gear_hover/descend/ascend/travel/calibration`，默认全 `MEDIUM`（`calibration` 默认 `SLOW`）。
- `RobotService.move_to` / `move_line_to` / `goto_waypoint` / `go_home` 的 `speed_gear` 默认改为 `None`，缺省走 `config.speed_gear_travel`；显式传参优先。
- `RobotService.pick_at` / `place_at` 的 `speeds=None` 默认分支改为从 config 三挡构造 `PickPlaceSpeeds`。
- 新增只读属性 `RobotService.calibration_gear`，标定流程统一使用。
- `RobotService.reset()` 回原点走 `speed_gear_travel`。
- `RobotClient.set_speed` 方法及 `/api/debug/arm/speed` 端点删除；调试页命令终端不再支持 `SPEED`。
- 前端 `ConfigPanel.vue` 对 `speed_gear_*` 字段渲染五挡下拉。

## 默认行为不变性

全部默认 `MEDIUM`（倍率 1.0）等价于原固定速度，部署后行为与改造前一致。

## 真机验证注意事项

- 真实 AUBO 必须从 `VERY_SLOW`、空载开始逐挡验证后再上调。
- `descend`（下降吸/放）是最危险段，`pick_at` 与 `place_at` 共享该字段，需优先验证。
- 上调 `travel` 挡位时注意观察位/回原点路径是否有干涉。
- 标定流程默认 `SLOW`，如现场需提速可单独调整 `speed_gear_calibration`。

## 测试结果

未新增独立测试：本改动为配置默认值与调用点替换，`RobotClient` / `SpeedGear` 的挡位校验与 `RobotService` 抓放序列由既有单测覆盖。后续与 issue #138 相关回归一起执行。
