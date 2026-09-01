# 2026-09-01 ImagePreview 组件全量 i18n（issue #1083）

## 背景

issue #1083（building 侧静态扫描存疑票，已独立复查确认属实，低/中等级）：首页任务图片流组件 `ImagePreview.vue` 约 10 处用户可见文案硬编码中文，不走 vue-i18n，英文模式下文案混杂；同时 `imagePreview.title` / `imagePreview.empty` 两个 locale 键成为无引用死键。

历史追溯：`15a5598d` 确立"所有组件硬编码中文替换为 `$t()`"契约；`5b34b13e`（#294）重写组件为首页任务图片流时回退硬编码，后续 `4ee9c6be` / `400c7cc3` / `2fad3ec9` 只补了 `activity.*` 局部 i18n，状态/历史/选择标签被遗漏。

## 变更

- `locales/zh.json` / `en.json`：`imagePreview` 下新增 `waitingForCapture`、`imageUnavailable`、`historyTitle`、`backToLatest`、`newPhotos`（带 `{count}` 占位）、`noOverlay`、`detectionCount`（带 `{count}` 占位）、`status.*`（5 种）、`selection.*`（3 种）；删除死键 `title` / `empty`。
- `ImagePreview.vue`：模板 8 处硬编码文案改为 `$t(...)`；`status()` / `selectionLabel()` 改为 `$te` 守卫 + `$t` 映射，未知值分别兜底为 `record.status` 原值 / `selection.candidate`。
- `tests/components/ImagePreview.test.js`：硬编码中文断言改为 i18n 键断言（测试 setup 中 `$t` mock 返回键名，天然语言无关）；新照片计数补充 `vm.newCount` 断言。

## 测试结果

- 前端 `npm test`：10 文件 48 用例全部通过（含改后的 ImagePreview 3 用例）。
- `npm run build`：通过，产物 `dist/` 一并更新提交。

## 遗留

- 六色词表（`COLORS` / `COLOR_KEYS` 中文键）与 ColorCalibView 的 `COLORS` / `COLOR_HEX` 属同一颜色知识跨组件重复，复查建议单开去重 follow-up，本票未处理。
