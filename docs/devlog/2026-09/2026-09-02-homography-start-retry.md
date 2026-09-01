# 2026-09-02 issue 1076 HomographyView start 409 强制重试路径无错误处理

## 问题核实

`HomographyView.vue` 的 `onHomoStart` 中，start 收到 409（会话互斥，后端 `sweep.py` 已存在会话且非 force 时抛
`HomographySessionError({"message": ..., "session": ...}, status_code=409)`，detail 为结构化对象）后经
`window.confirm` 二次确认，确认即以 `force: true` 重试。原实现 634 行：

```js
startRes = await api.homographyStart({ ...startPayload(), force: true })
```

该行位于 catch 块内，**无任何二次错误保护**。重试请求若失败（运动会话建立失败 503 / anchor z 校验拒绝 400 /
网络错误），异常从 catch 逃逸出整个 try，`finally` 只复位 busy，UI 零反馈（Vue 未配置 errorHandler，仅 console.error），
`homoActive` 不置位、步骤条不出现——操作工以为强制接管成功并等待归中定位自动跑，实际无会话。属实、真问题（中等）。

## 改动

仅改前端 `HomographyView.vue`，最小改动、不堆兜底、不改后端契约、不改成功路径语义：

- 新增方法 `startWithConflictRetry(payload)`：409 二次确认后的 force 单次重试独立封装，重试失败走统一
  `this.notify(String(e.message || e), true)` 通道（与首次失败路径同一通道），失败返回 `null`。
- `onHomoStart` 409 分支改调 `this.startWithConflictRetry(startPayload())`；try/finally 之后加
  `if (startRes === null) return` 守卫，重试失败不进入会话态（不复位 homoActive 等）。
- 409 确认拒绝的静默返回语义不变；busy 复位仍由 finally 统一收口。
- `frontend/dist/` 已随本变更重建（`npm run build`），随 PR 一并提交。

## 测试结果

- `frontend` 新增 `tests/views/HomographyView.test.js`（3 例，api mock 模式照 HomeView/ToolCalibView 先例）：
  1. 409 → 确认 → force 重试失败：断言 notify 错误提示 + `force: true` 载荷 + busy 复位 + 不进入会话态（核心回归）；
  2. 409 → 确认 → force 重试成功：进入会话态（守卫不误伤成功路径）；
  3. 409 → 确认拒绝：静默返回且不发 force 请求。
- `npm ci && npm test`：16 文件 83 用例全通过（新增 3 例）。
- `npm run build`：构建成功。

## 遗留 / 下一步

- 无。前端门禁（npm test + build）已本地全绿；后端未改动。
