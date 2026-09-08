# 2026-09-07 issue #1824 HomographyView 色值表统一消费颜色目录

## 变更功能点

- `HomographyView.vue` 删除本地硬编码 `COLORS`（六色 zh/en/hex）与 `COLOR_HEX`（en→hex）双表，改为消费颜色目录 store（`stores/colorCatalog.js`，`GET /api/calibration/color/catalog` 读取缓存）：
  - 选色下拉 / 槽位计数表的 `colors` 改为 computed：catalog 九色按 en 过滤出六色子集（红橙黄绿蓝紫，#1812 规格豁免的标定块选色口径，保留为 `HOMOGRAPHY_COLORS_EN` 常量），en/zh/hex 均取自 catalog 行
  - `drawOverlay` 画框取色改用 `displayHexByEn()`，未知色回退 `#ff0000` 不变（顺带修复：青/粉/棕检测框从前回退红色，现在取 catalog 真色）
  - `mounted` 的 `Promise.all` 加 `loadColorCatalog()`；store 契约不回退手写色表，加载失败时下拉/表格为空态
- `tests/views/HomographyView.test.js`：api mock 补 `colorCalibCatalog`；新增 describe「颜色目录消费（issue #1824）」两例——六色子集过滤与行内容来自 catalog（zh 占位值锁死不复制色表）、catalog 加载失败时 colors 为空
- `gui/AGENTS.md`：catalog 消费方清单补 `HomographyView.vue` 及六色子集口径说明

后端零改动（catalog 接口 #1812 已就位），消除 hex 双表漂移风险。

## 测试结果

- 前端 `vitest run` 全量：17 文件 91 测试全部通过（含新增 2 例）
- `vite build`：通过
- 后端 pytest：未跑（无 Python 改动）

## 双轴评审（1 子代理顺序跑 Standards + Spec）

- Standards：0 硬违规。采纳 S3（子集 Set 提升模块级）、S2（gui/AGENTS.md 故障态措辞改为如实描述 HomographyView 空态）、S4 部分（fixture `tray_allowed` 对齐生产、正向路径改走公开 `loadColorCatalog`）；不采纳 S1（`tray_allowed` 过滤会耦合「标定块选色」与「托盘槽位」两个业务口径，issue 要求保留显式六色子集）
- Spec：核心三条（store 消费/六色子集保留/双表删除）均落实，无实现错误；SP1 同 S2 已修；SP2（青/粉/棕画框色变化）为删表必要连带，jsdom 无 canvas 上下文，不加画框测试，行为变化见上文记载
- 评审后前端 vitest 全量复跑：17 文件 91 测试全过

## 遗留问题

- 无
