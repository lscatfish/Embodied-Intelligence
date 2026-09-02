# 2026-09-01 前端四处会话手写轮询统一 SerialPoller

## 变更

- issue #1079：`PlacementCorrectionView.vue`（`pollAutomatic`/`pollManual`）、`VerticalityView.vue`（`pollJogging`）、`ToolCalibView.vue`（`pollSession`）四处手写 while+setTimeout 轮询循环统一替换为 `SerialPoller`（单飞、页面隐藏暂停并中止在途请求、失败退避、代次隔离），消除与既有抽象的重复实现。
- 轮询生命周期改为 `watch stage → syncPolling()`：进入会话 stage（automatic/manual、jogging、tip）建立并启动轮询器，离开即 `stop()`（中止在途请求，杜绝旧响应晚到覆盖 confirm/cancel 新写入的竞态）；卸载兜底 `stop()`。
- `PlacementCorrectionView` 保留两相位端点语义：automatic 期轮全量 `/placement-correction`（step 进度），manual 期只轮 `/session`（内存投影，无样本盘读）；`start()` 保留乐观置 automatic（后端 start POST 内部驱动完整 automatic 步、长阻塞），新增 `startInFlight` 守卫丢弃早于后端建会话的「无会话」旧轮询响应，防乐观态被回滚。
- 三视图轮询 `onError` 接入既有错误横幅（对齐 `PlacementCompensationView` 惯例：轮询成功清错、失败展示），消除持久 5xx 静默空转。
- `api.js` 四个 GET 封装透传 `{ signal }`（对齐 `debugArmPose` 惯例），供 AbortController 中止。
- issue #1082：删除 `ArmMovePanel.vue` 遗留死代码 `poll()`（全仓无调用方）。
- `gui/AGENTS.md` 轮询参数清单补记三处会话轮询（500ms 随 stage 启停）。

## 测试

- `cd src/embodied_agent/gui/frontend && npm test`：13 文件 60 用例全过（新增 `tests/views/VerticalityView.test.js`、`ToolCalibView.test.js`、`PlacementCorrectionView.test.js`，锁轮询器随 stage 启停、端点分相位选择、start 在途守卫、卸载停止）。
- `npm run build` 通过，`frontend/dist/` 随 PR 提交。

## 遗留

- `pollAutomatic` 的 mounted 恢复路径旧实现吞错无提示的问题已由 `onError` 接线覆盖，无需单独处理。
