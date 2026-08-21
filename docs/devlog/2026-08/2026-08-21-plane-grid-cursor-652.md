# 2026-08-21 平面标定阶段 B 网格游标闩锁修复（issue #652）

## 背景

用户验收 #649 双模块标定流程时发现：阶段 A 用网格扫点扫满 9 点后，进入阶段 B（台面）再点「9 点网格自动扫描」完全无反应，只能用「拍照」手动拍。

## 根因（前后端双重闩锁）

- 后端 `plane_session.confirm_slots()` 切阶段时不重置 `session.grid_index/grid_done`，阶段 B `grid_sweep(None)` 游标 9 越界抛 400；
- 前端 `HomographyView.vue` 的 `planeGridIndex/planeGridDone` 只在 `onPlaneStart()` 重置，`planeRunGridSweep()` 循环条件 `!planeGridDone` 直接不成立——一次请求都不发，静默无操作。

## 修改文件

- `src/embodied_agent/calibration/plane_session.py` — `confirm_slots` 进入阶段 B 时 `grid_index=0 / grid_done=False`；本阶段网格扫满后再扫给明确文案「本阶段网格已扫完，可用『拍照』或点动换位后补拍」，替代对用户无意义的序号越界
- `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` — `onPlaneConfirmSlots` 以后端响应的 `grid_index/grid_done` 为准同步前端状态（状态真相在后端会话）；dist 重建同提交
- `tests/embodied_agent/vision/test_plane_session.py` — 新增 `test_grid_cursor_resets_entering_table_phase` 回归：阶段 A 扫满 → confirm_slots → 阶段 B 网格可扫、以源区观察位为中心、扫满后再扫报「已扫完」
- `src/embodied_agent/gui/AGENTS.md` / `src/embodied_agent/calibration/AGENTS.md` — 平面会话条目补网格游标随阶段切换归零的语义

## 测试结果

- `tests/embodied_agent/vision/test_plane_session.py`：16/16 通过（含新回归）
- 前端 `npm test`：26/26 通过；`npm run build` 通过
- 全量后端测试：见 PR 描述

## 同轮登记（不在本票修）

- issue #653：标定/配置数据内存缓存与磁盘文件脱节（运行中手动删文件不生效、删除路径双轨）——实例为 `_cached_tool_tip` 启动时快照；#648 会拆掉该实例，但模式需全仓扫描，后排
- 用户验收发现的操作定序问题（陈旧 t̄ 污染 anchor、阶段 B 块放托盘板上导致台面存档 +6mm）已通过重标定解决，非代码缺陷；阶段 B sanity 告警文案「台面高于槽底，标定块可能还在托盘上」被用户误读为「槽要比托盘低」，后续可考虑文案优化

## 遗留问题 / 下一步

- #648（锁抓取 rz + 下线尖点标定链）：大改，主会话亲自施工
- #653：全仓扫描同类缓存脱节实例后逐项收口
