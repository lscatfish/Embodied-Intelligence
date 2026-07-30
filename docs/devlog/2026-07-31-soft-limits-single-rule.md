# 软限幅收口为单规则（仅 Z 下限）

> GitHub issue #120。把机械臂软限幅从"多规则"收口为唯一一条规则：move_to / move_line_to / move_rel / goto_waypoint 的运动目标位姿 z 不得低于 `z_lower_m`（极限层），越界抛 ValueError 中止、不钳位。

## 背景

此前软限幅存在三条规则（XY 半径 + Z 下限 + 抓放启动前预检），实际使用中发现多规则一刀切挡住正常操作：

1. XY 半径限制会误拒合法移动目标；
2. 抓放启动前预检与保存时 warnings 重复报告同一个配置矛盾；
3. 调试界面频繁报错，干扰调试。

本次删除 XY 半径限制、抓放启动前预检与 warnings 机制，只保留 Z 下限一条规则。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/config.py` | 删除 `xy_radius_m` 字段、派生属性 `pick_floor_z`（无消费者）与 `soft_limit_warnings()`；保留 `z_lower_m`（默认 0.0，「运动参数」分组，.env 持久化）。 |
| `src/embodied_agent/robot/service.py` | `_check_soft_limits` 改名 `_check_z_lower(z)`（单规则单参数名实相符），删除 XY 分支；删除 `_check_pick_floor()` 及 `pick_at()` / `place_at()` 里的调用——抓放通道从此无任何 Z 保护（用户已接受风险）；保留越界抛 `ValueError` 中止、不钳位，只检目标位姿不监控轨迹，`go_home()` / `rotate_rel()` 不校验。 |
| `src/embodied_agent/debug/arm_routes.py` | `/api/debug/arm/limits` 读写响应删除 `xy_radius_m` 字段，POST 响应删除 `warnings` 字段。 |
| `src/embodied_agent/gui/routes.py` | `POST /api/config` 响应删除 `warnings` 字段。 |
| `src/embodied_agent/gui/frontend/src/components/ArmMovePanel.vue` | 删除 XY 半径输入框、showWarn 与琥珀色警示样式，软限幅栏只剩 Z 下限。 |
| `src/embodied_agent/gui/frontend/src/views/HomeView.vue` | 删除保存配置时的 warnings alert。 |
| `src/embodied_agent/gui/frontend/src/locales/zh.json`、`en.json` | 删除 `xyRadius`、设置页 `warnings` 等失效文案。 |
| `tests/agent/test_robot_service.py` | `TestSoftLimits` 删 XY 越界与 `pick` / `place` 最低点预检用例，保留 Z 下限越界拒绝 / 边界放行 / `go_home` / `rotate_rel` 不受影响。 |
| `tests/agent/test_core_modules.py` | 删除软限幅 warnings 相关用例。 |
| `tests/debug/test_arm_routes.py` | `TestArmLimits` 适配无 `xy_radius_m` / 无 `warnings` 的读写语义。 |
| `tests/gui/test_routes.py` | 删除 `TestConfigEndpoint` warnings 用例。 |
| `docs/design/01-config.md`、`docs/design/04-robot.md` | 同步单规则描述，删除 `xy_radius_m` / `pick_floor_z` / `soft_limit_warnings` 相关表述。 |

## 测试结果

- `uv run pytest tests/`：**701 passed, 8 skipped**。
- `ruff check src tests`：2 个存量 E501（`cli.py:344`、`tests/vision/test_calibration_api.py:89`），与本次无关。
- 前端 `vite build` 通过。

## 设计语义

- **单规则**：唯一规则 = 运动目标位姿 z ≥ `z_lower_m`，越界抛错中止、不钳位。
- **只检目标**：只校验运动命令的目标位姿，不监控插值轨迹的瞬态越界。
- **抓放通道无 Z 保护**：`pick_at()` / `place_at()` 不再做启动前预检，风险由现场操作者承担；需要收紧时可在设置页或调试移动面板热调 `z_lower_m`。

## 遗留

- `.env` 里可能残留 `XY_RADIUS_M` 行，无害（`save()` 对不认识的键原样保留），可手动删除，不写迁移逻辑。
- `ruff` 有 2 个存量 E501，与本次无关。
