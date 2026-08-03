# 2026-08-01 设置页配置面板字段名国际化

## 背景

设置页配置面板（`src/embodied_agent/gui/frontend/src/components/ConfigPanel.vue`）原本直接渲染后端 `AppConfig.to_groups()` 下发的原始字段名（如 `hover_clearance` 等），中文界面下可读性差。本次改动为配置字段 key 增加中英文标签映射，同时保留后端字段名不变、保存行为不变。

## 改动

- **前端标签渲染**：`ConfigPanel.vue` 字段标签改为 `fieldLabel(key)` 渲染：
  - 若 `vue-i18n` 已收录该 key（`$te` 判断），显示对应翻译；
  - 未收录字段回退原始 key；
  - label 增加 `title` 属性，悬停可查看原始英文 key。
- **翻译表补全**：在 `locales/zh.json` 与 `locales/en.json` 的 `configPanel` 节点下新增 `keys` 子表，覆盖后端 `to_groups()` 全部 38 个去重字段，按以下 8 组组织：
  - 运动参数
  - 网络
  - AI 大模型
  - 坐标解算
  - 视觉
  - 语音
  - 任务
  - 日志
- **方案文档**：新增 `docs/superpowers/specs/2026-08-01-config-panel-key-i18n.md` 记录实现范围与决策。

## 明确不做

- 下拉枚举值（`VERY_SLOW` 等五挡速度）保持英文，不翻译。
- 后端 `to_groups()` 字段结构不变；`speech_url` / `ai_base_url` 等跨组重复出现的 key 维持现状，翻译表按 key 名索引，两处显示同一标签。

## 修改文件

- `src/embodied_agent/gui/frontend/src/components/ConfigPanel.vue`
- `src/embodied_agent/gui/frontend/src/locales/zh.json`
- `src/embodied_agent/gui/frontend/src/locales/en.json`
- `docs/superpowers/specs/2026-08-01-config-panel-key-i18n.md`

## 验证

- `vite build` 构建通过。
- Playwright 实测中文/英文界面标签渲染正常，label 悬停显示原始英文 key tooltip。
- 保存回归验证：配置保存仍向 `POST /api/config` 提交原始英文 key，未引入字段名转换。
- 全量 pytest：`784 passed, 8 skipped`。
