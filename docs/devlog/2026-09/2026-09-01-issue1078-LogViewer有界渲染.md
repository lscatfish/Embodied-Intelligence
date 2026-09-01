# 2026-09-01 LogViewer 有界渲染与 live 缓冲软上限

## 变更

- issue #1078：`LogViewer.vue` 落实设计文档「可见窗口渲染」要求——日志行等高（`.log-list` 显式 `line-height: 20px`），按滚动位置只渲染视口上下各 10 行缓冲窗口，窗口外以等高 spacer 占位，DOM 节点数恒定，长会话不再全量渲染整表。
- live 缓冲软上限 `MAX_ENTRIES = 20000`：`log.entry` 推送超限丢最旧条目，并把该源翻页游标 `oldestBySource` 前移到被丢条目 time——`loadOlder` 从文件按新游标续读被丢区间，历史无断档、游标只前移不回退。
- `filtered` 过滤逻辑、Socket 契约、后端行为零改动；`atBottom`/跟随/翻页定位（`scrollTop` 增量恢复）在 spacer 布局下语义不变。
- `onScroll` 顺带同步 `scrollTop`/`viewportHeight` 作为窗口定位基准（jsdom 无布局时保留缺省 320）。

## 测试

- `cd src/embodied_agent/gui/frontend && npm test`：11 文件 52 用例全过（新增 `tests/components/LogViewer.test.js`：300 条只渲染 36 行窗口并随滚动平移、搜索过滤经窗口呈现、软上限丢弃后游标前移且 `readLogBefore` 以新游标续读、live 推送即时入窗）。
- `npm run build` 通过，`frontend/dist/` 随 PR 提交。

## 遗留

- 无。entries 数组内存上限取 2 万条（比赛全天量级截断到最近数小时，更早历史经翻页从文件补）；如现场需要更长窗口可调 `MAX_ENTRIES` 常量。
