# 2026-09-02 issue 1087 onSaveZone 保存后刷新观测站位

## 功能点

`CalibrationView.vue` `onSaveZone`（「拍照区」表保存按钮）保存点位后此前只做 `loadZones()` + `loadWaypoints()`，漏 `loadStations()`——任务二观测站位分组头部的主观察位「已示教/未示教」数据源是 `GET /api/observation-stations`，保存 `source_area_obs`/`target_area_obs`（即主观察位，`POST /api/zones/save` 经 `gui.waypoints.set` 落盘）后 taught 在后端已翻转，但前端展示停留挂载时旧值，操作工误判保存失败而重复走位示教。本次在 `onSaveZone` 的 run 块内补 `await this.loadStations()`，与同文件 `onCaptureWp`/`onClearWp`/`onSaveNote` 的「三刷新」约定对齐；warning 软提示（issue #632）保留、语义不变，后端零改动，前端契约不动。

## 测试结果

- 新增 `frontend/tests/views/CalibrationView.test.js`（本组件此前零覆盖）：两用例——(1) 保存 `source_area_obs` 后 `getObservationStations` 被再次调用、`stationsView` 主观察位 taught 由 false 翻 true；(2) save zone 带扫点可达性软警告时仅 toast 提示（`notify` 断言），观测站位仍刷新。均为 api.js mock（`vi.hoisted`，照 HomeView/ToolCalibView 惯例）。
- 前端 CI 等效门禁全绿：`npm ci` 成功；`npm test` 16 文件 82 用例全通过（含新增 2 例）；`npm run build` 构建成功，`dist/` 随变更重建（CalibrationView scoped hash 变化致 index.css 一行差异，属预期）。
- 后端 Python 未改动，未跑全量 pytest。

## 遗留 / 下一步

- 可选收敛（本票未做）：`loadZones`/`loadWaypoints`/`loadStations` 在页内多处构成重复「三刷新」元组，可抽私有 `refreshAll()` 减少此类遗漏面，另开票。
