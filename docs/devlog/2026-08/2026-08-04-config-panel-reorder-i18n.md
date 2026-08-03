# 2026-08-04 配置面板标定/日志换序 + 标定 i18n 补全

## 背景

首页配置面板（`ConfigPanel.vue`）按后端 `AppConfig.to_groups()` 分组键序渲染，存在两处问题（issue #227）：

1. 分组顺序不符合现场调参习惯：「标定」（anchor 校验与扫点质量门两项参数）排在列表中部，「日志」垫底。
2. 「标定」分组自 issue #190 引入后一直未补 i18n 翻译，界面上显示原始 key（`configPanel.groups.标定`、`anchor_min_drop_m`）；翻译表还残留 4 个已无对应分组的旧 key（视觉参数/语音参数/任务参数/点位文件）。

## 改动

- **后端换序**：`AppConfig.to_groups()` 将「标定」与「日志」两组字面交换。新顺序：网络 → AI 大模型 → 坐标解算 → 运动参数 → 日志 → 视觉 → 语音 → 任务 → 标定。仅调字典相对位置，字段成员/字段名不变，`.env` 持久化与热更新契约不受影响。
- **i18n 补全**（zh.json / en.json 的 `configPanel` 节点）：
  - `groups` 新增 `标定`（en: Calibration）；删除残留 key `视觉参数` / `语音参数` / `任务参数` / `点位文件`。
  - `keys` 新增 `anchor_min_drop_m`（anchor 与观察位最小落差（米）/ Min Anchor Drop (m)）、`sweep_min_confirmed_ratio`（扫点最低确认比例 / Min Confirmed Sweep Ratio）。
- **测试**：`tests/agent/test_core_modules.py::TestConfig` 新增两条：
  - `test_group_order_logging_before_calibration`：断言「日志」在「标定」前、标定垫底，锁定交换语义。
  - `test_config_groups_i18n_coverage`：双向校验 `to_groups()` 分组/字段与 zh/en 翻译表一一对应，防「分组新增未补翻译」与「翻译表残留旧 key」两类回归。
- **设计文档同步**：`docs/design/01-config.md`、`docs/design/08-gui.md` 的分组列表更新为新顺序（08-gui 原先漏掉「标定」，一并修正）。

## 明确不做

- 放置矫正页（`PlacementCorrectionView`）添加 ArmMovePanel/机械臂移动面板——该页 manual 阶段已有六自由度 jog-grid，经 grill 后撤销。
- 新增前端测试基建（vitest/playwright）。
- 除「标定」「日志」外的其他分组重排；`to_groups()` 字段成员与字段名不动。

## 评审跟进（code-review 遗留项修复）

- `en.json`：「坐标解算」英文标签由误导的 "Coordinate Calibration" 修正为 "Coordinate Transform"（与 `transform/coordinate.py` 模块名一致）。
- `config.py`：抽取模块常量 `CONFIG_GROUP_KEYS` 作为分组顺序契约，顺序测试改引用该常量锁定全序（消除测试内散落的中文字面量）。
- `docs/design/08-gui.md`：配置面板 ASCII 分组草图改为两行展示全部 9 组（原缺日志/任务/标定、顺序旧）。

## 修改文件

- `src/embodied_agent/config.py`
- `src/embodied_agent/gui/frontend/src/locales/zh.json`
- `src/embodied_agent/gui/frontend/src/locales/en.json`
- `tests/agent/test_core_modules.py`
- `docs/design/01-config.md`
- `docs/design/08-gui.md`

## 验证

- 两个新测试先红后绿（顺序断言：原 `日志` idx 8 / `标定` idx 4 → 交换后通过；i18n 完备性：原 `zh.json 分组缺翻译: {'标定'}` → 通过）。
- 全量 pytest：`940 passed, 8 skipped`。
- `ruff check` 与 `mypy`（config.py）通过；zh/en JSON 解析有效。
- 前端 `vite build` 通过（见下）。
- 遗留：无。
