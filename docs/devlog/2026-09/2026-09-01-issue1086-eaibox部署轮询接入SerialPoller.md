# 2026-09-01 issue #1086：EaiBoxPanel 部署进度轮询接入 SerialPoller

## 变更

- `EaiBoxPanel.vue` `deploy()` 部署进度轮询从手写 `for(;;)` + `setTimeout(1500)` 改为 `SerialPoller`：单飞、页面隐藏暂停并中止在途请求、`beforeUnmount()` 经 `stop()` 用 AbortController 取消在途（issue #1086，已判真问题；#322 引入统一轮询时本文件漏迁移）。
- `api.js` `eaiBoxDeployStatus` 增加 `options` 参数透传 `signal`（对齐 `getServiceStatus` 先例）。
- `loading` 语义不变：部署期间禁用按钮（「部署中…」），终态（`running=false`）或失败才复位；status 请求失败保持原「中止跟踪」行为，不新增兜底。后端 409 单任务守卫与 REST 契约零改动。

## 测试

- 新增 `frontend/tests/components/EaiBoxPanel.test.js` 3 条：部署进行中卸载后不再发 status 请求（核心回归）、终态（running=false）停轮询并复位 loading、部署请求失败不启动轮询。
- `npm test`：11 文件 51 用例全通过；`npm run build` 已重建并提交 `frontend/dist/`。CI「前端测试与构建」绿，Python/仿真 job 因纯前端改动自动跳过。

## 遗留

- 部署中切走再切回，新实例 `mounted()` 只调 `status()` 不追部署进度（部署是否完成、结果如何不展示）——复查评论已指出，属独立 UX 缺口，本次未纳入修复范围，如需另开票。
