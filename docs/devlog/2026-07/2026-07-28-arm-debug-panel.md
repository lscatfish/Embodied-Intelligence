# 2026-07-28 机械臂手动调试页（debug 子包）

## 背景
issue #67：在 `/debug` 页面新增机械臂手动调试面板，支持笛卡尔 6 自由度 jog、实时位姿、点位快捷操作。视觉调试从 `gui/debug_routes.py` 迁入新 `debug/` 子包统一管理。对应 issue #21 预留的机械臂卡片。

## 修改文件

### 新增
- `src/embodied_agent/debug/__init__.py` - debug 子包入口
- `src/embodied_agent/debug/router.py` - `create_debug_router` 聚合 arm + vision
- `src/embodied_agent/debug/arm_routes.py` - 机械臂调试 REST API（`/api/debug/arm/*`）
- `src/embodied_agent/debug/vision_routes.py` - 视觉调试路由（从 `gui/debug_routes.py` 迁入，逻辑原样保留）
- `src/embodied_agent/gui/frontend/src/components/ArmDebugPanel.vue` - 机械臂调试面板
- `src/embodied_agent/gui/frontend/src/components/VisionDebugPanel.vue` - 视觉调试面板（从 DebugView 拆出）
- `tests/debug/__init__.py`
- `tests/debug/test_arm_routes.py` - 机械臂路由测试（28 测试）
- `tests/debug/test_vision_routes.py` - 视觉路由测试（从 `tests/gui/test_debug_routes.py` 迁入）

### 修改
- `src/embodied_agent/cli.py` - `create_debug_router` 导入改从 `debug.router`
- `src/embodied_agent/gui/frontend/src/views/DebugView.vue` - 拆为上下两 panel（机械臂上 + 视觉下）
- `src/embodied_agent/gui/frontend/src/api.js` - 加 arm debug 方法
- `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json` - 加 `debugView.arm` i18n
- `src/embodied_agent/gui/frontend/dist/*` - 前端构建产物

### 删除
- `src/embodied_agent/gui/debug_routes.py` - 迁移到 `debug/vision_routes.py`
- `tests/gui/test_debug_routes.py` - 迁移到 `tests/debug/test_vision_routes.py`

## 新增功能
- 笛卡尔 6 自由度 jog（XYZ ± 平移 + RPY ± 旋转），点按 / 键盘 / 长按三种交互
- 实时位姿 250ms 轮询（位置 mm + RPY 度 + 四元数）
- 速度 / 位置步长 / 旋转步长可调（默认 0.10 m/s、10mm、5°）
- 软限幅预检（XY 半径 0.85m / Z 下限 0.0m，`/limits` 端点可调）
- 长按松手即停（前端定时循环 `/jog` + `/jog_stop`，多重保险：mouseup/mouseleave/keyup/visibilitychange/blur）
- 点位快捷 Goto / Save（复用 `WaypointManager`）
- 急停 STOP / Home / Grip / Release / Light
- 键盘映射（WASD/QE 平移 + UIO/JL 旋转），网页显示键位说明

## 测试结果
- `tests/debug/` + `tests/gui/`：124 passed
- 全套 `tests/`：507 passed, 8 skipped, 0 failed（100s）
- `ruff check src/embodied_agent/debug/ tests/debug/`：All checks passed
- 前端 `vite build`：成功（dist 284KB JS）

## 设计决策
- 笛卡尔 jog 用现成 `move_rel`/`rotate_rel`，不动 Lua / robot 已测试模块
- 长按连续改为**前端定时循环调 `/jog`**（原 spec 后端 `asyncio.Task`，但 HTTP TestClient 接缝难可靠测试后台 task，简化为前端循环，仍保持单一 HTTP 接缝）
- 软限幅只对平移轴（旋转不改变位置，不限位姿）
- 单位前端 mm / 度，后端转 m / 弧度
- 软限幅阈值运行时可调（`/limits` 端点，in-memory，不持久化）

## 遗留 / 下一步
- 软限幅阈值上机按实际台面 / 空间调整（默认值保守）
- 真机联调验证长按 / 点按 / 键盘交互
- 关节空间 jog（j1…j6）未做（out of scope，需扩展 Lua + `RobotClient`）
- 前端 Playwright E2E（AGENTS.md 待完成项，本次未做）
