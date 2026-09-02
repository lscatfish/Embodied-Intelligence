# 2026-08-29 issue #998：删除前端 calibDetect 死函数（layer/purpose 契约残留清理）

## 变更点

- `src/embodied_agent/gui/frontend/src/api.js`：删除 `calibDetect(waypoint, color, layer, purpose)`——全前端零调用方的死函数。后端 `POST /api/calibration/detect` 契约为 `{color, waypoint, zone}`，`layer`/`purpose` 是 #590 全局相机模型改造（df389ee9 删后端字段）后前端未同步清理的残留。
- `src/embodied_agent/gui/frontend/dist/`：随源码删除重建（vite build，产物 hash 更新）。

## 根因（诊断结论，已落档 issue #998）

`layer` 来自早期视觉调试面板时代（调用方 VisionDebugPanel 已于 1f69295f 删除）；`purpose` 是 #159 加参时已无调用方；后端删字段是 #590 的主动设计，非漏收。

## 测试结果

- 前端 vitest：42/42 通过。
- 后端 `tests/embodied_agent/gui/`（test_routes / test_route_contract / test_waypoint_zones）：70/70 通过。

## 遗留

无。后端 `/api/calibration/detect` 契约不变，无后端改动。
