# Z 轴极限层软限幅接入 Web 界面并收口到 RobotService

> GitHub issue #87。软限幅（XY 半径 + Z 下限=极限层）从后端内存字典迁移到 AppConfig，与设置页共享同一份配置；RobotService 统一做目标预检，越界抛 ValueError 中止、不钳位。

## 背景

机器人 Z 轴高度模型：

- 拍照层 = 观察位点位（视觉拍照位）
- 工作层 = `work_z`
- 极限层 = `z_lower_m`，Z 不允许低于极限层

此前后端已在 `debug/arm_routes.py` 预留 `/api/debug/arm/limits`、前端 `api.js` 也封装了 `debugArmGetLimits` / `debugArmSetLimits`，但：

1. 软限幅阈值存在内存 dict，重启即丢；
2. 前端只有 API 封装，没有 UI 入口；
3. 限幅校验散落在调试路由，没有收口到 RobotService，自动抓放通道不受保护。

本次把软限幅字段并入 `AppConfig` 的「运动参数」组，持久化到 `.env`；`RobotService` 对所有运动命令目标做预检；`debug/arm_routes.py` 只负责读写配置并把 service 抛出的 `ValueError` 转 400。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/config.py` | 新增 `z_lower_m: float = 0.0` / `xy_radius_m: float = 0.85` 字段并入 `to_groups()`「运动参数」组；新增派生属性 `pick_floor_z = safe_height − descend_distance`；新增 `soft_limit_warnings()`，在 `z_lower_m` 高于抓放最低点时返回“所有自动抓放将被拒”警告。 |
| `src/embodied_agent/robot/service.py` | 新增 `_check_soft_limits()`（XY 半径 + Z 下限目标预检，越界抛 `ValueError`）并收口到 `move_to()` / `move_line_to()`；`move_rel()` 先读当前位姿算目标再预检；新增 `_check_pick_floor()` 在 `pick_at()` / `place_at()` 启动前校验 `pick_floor_z ≥ z_lower_m`；越界一律抛错中止、不钳位；`go_home()` / `rotate_rel()` 不校验。 |
| `src/embodied_agent/debug/arm_routes.py` + `debug/router.py` | 删除内存 limits dict 与 `_check_soft_limits` / `_check_rel_target`，越界改由 service 抛 `ValueError` 转 400；`GET/POST /limits` 改为读写 `AppConfig` 并 `save()` 落 `.env`，POST 响应带 `warnings`；`create_arm_router()` / `create_debug_router()` 签名加 `config` 参数（`cli.py` 调用点同步传入）。 |
| `src/embodied_agent/gui/routes.py` | `POST /api/config` 响应新增 `warnings` 字段（保存不拦矛盾组合）。 |
| `src/embodied_agent/gui/frontend/src/api.js` | 已封装 `debugArmGetLimits()` / `debugArmSetLimits()`，本次无需新增。 |
| `src/embodied_agent/gui/frontend/src/components/ArmDebugPanel.vue` | jog 区上方新增软限幅栏（Z 下限 / XY 半径两个数字输入，回车/失焦即存，复用 `debugArmGetLimits` / `debugArmSetLimits`；warnings 用琥珀色警示样式）。 |
| `src/embodied_agent/gui/frontend/src/views/HomeView.vue` | 保存配置时 `alert` 展示 `warnings`。 |
| `src/embodied_agent/gui/frontend/src/locales/zh.json`、`en.json` | 补软限幅相关文案（`limits`、`zLower`、`xyRadius`、`limitsSaved`、设置页 `warnings` 等）。 |
| `tests/agent/test_robot_service.py` | 新增 `TestSoftLimits`（`move_to` / `move_line_to` / `move_rel` / `goto_waypoint` 越界拒绝、边界放行、`pick` / `place` 最低点校验、`go_home` / `rotate_rel` 不受影响）。 |
| `tests/agent/test_core_modules.py` | `TestConfig` 新增软限幅字段/分组/warnings 用例。 |
| `tests/debug/test_arm_routes.py` | `_make_client()` 接入真实 `AppConfig`（`save` 打桩），越界用例改为模拟 service 抛 `ValueError → 400`；`TestArmLimits` 重写为读写 config + save + warnings 语义。 |
| `tests/gui/test_routes.py` | `TestConfigEndpoint` 新增 warnings 用例。 |

## 测试结果

- `uv run pytest tests/`：**648 passed, 8 skipped, 0 failed**。
- `ruff check` 通过。
- 前端 `vite build` 通过。

## 设计语义

- **目标预检**：只校验运动命令的目标位姿，机械臂插值轨迹的瞬态越界不监控。
- **无 FORCE 后门**：需要更低时应在 Web 调试页或设置页热调 `z_lower_m`，不保留任何强制绕过开关。
- **保存不拦、运行时拒绝**：`soft_limit_warnings()` 仅提示；真正的越界/矛盾由 `RobotService` 在运行时拒绝，保证配置可以灵活保存但运动不会失控。

## 遗留

- 无。上机后按实际台面调整 `z_lower_m` / `xy_radius_m` 即可。
