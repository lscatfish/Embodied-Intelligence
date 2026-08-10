# 配置面板字段名中文化（ConfigPanel key i18n）

日期：2026-08-01
状态：已对齐，待实施
分支：`frontend-dev`（worktree `.claude/worktrees/frontend-dev`）

## 背景

设置页配置面板（`ConfigPanel.vue:7`）直接渲染后端 `AppConfig.to_groups()` 下发的原始字段名
（`hover_clearance`、`speed_gear_descend` 等），中文界面下操作者看不懂，调参风险高
（运动参数直接关联撞机防护，issue #125 历史教训）。

组名已有 i18n（`configPanel.groups.*`），字段名没有。

## 目标

- 中文界面下配置面板字段名显示中文标签，英文界面显示可读英文标签。
- 原始英文 key 仍可查（对照 `.env` / `config.py` 的需要）。
- 未收录的新字段不炸版，回退显示原始 key。

## 非目标

- 不翻译下拉枚举值（`VERY_SLOW`/`SLOW`/`MEDIUM`/`FAST`/`VERY_FAST` 保持英文原样）。
- 不动后端：`to_groups()` 的分组结构与重复字段（`speech_url`、`ai_base_url`
  各出现两次）维持现状，翻译表按 key 名索引，两处重复自然显示同一标签。
- 不动组名翻译（`configPanel.groups.*` 已覆盖后端全部组名，含「视觉/语音/任务/日志」）。

## 方案

### 翻译表

zh.json / en.json 的 `configPanel` 下新增 `keys` 子表：

```json
"configPanel": {
  "title": "...",
  "groups": { ... },
  "keys": {
    "hover_clearance": "悬停余量（米）",
    ...
  }
}
```

### 模板渲染

`ConfigPanel.vue` 字段标签改为：

```vue
<label :title="key">{{ $te('configPanel.keys.' + key) ? $t('configPanel.keys.' + key) : key }}</label>
```

- 有翻译显示翻译，无翻译（后端将来新增字段）回退原始 key。
- `title` 属性提供悬停 tooltip，随时可对照原始 key。
- 下拉/输入控件逻辑不变。

### 验证

1. `npm run build`（或 dev）编译通过。
2. Playwright MCP 打开设置页截图核对：中文界面全部字段显示中文、悬停显示英文 key、
   未收录 key 回退正常；截图产物用完即删。
3. 保存流程回归：改一个值保存，`POST /api/config` 仍以下发原始 key 提交（翻译只影响展示层）。

## 翻译表（拟定，PR 逐条审）

### 网络

| key | 中文 | English |
|---|---|---|
| robot_host | 机械臂地址 | Robot Host |
| robot_port | 机械臂端口 | Robot Port |
| vision_host | 视觉盒地址 | Vision Box Host |
| vision_port | 视觉盒端口 | Vision Box Port |
| speech_url | 语音服务地址 | Speech Service URL |
| ai_base_url | 大模型 API 地址 | AI API Base URL |
| web_port | 网页端口 | Web Port |

### AI 大模型

| key | 中文 | English |
|---|---|---|
| ai_model | 模型名称 | Model Name |
| ai_max_tokens | 最大 Token 数 | Max Tokens |
| ai_temperature | 温度系数 | Temperature |
| ai_timeout_s | 请求超时（秒） | Timeout (s) |

### 坐标解算

| key | 中文 | English |
|---|---|---|
| camera_to_suction_dx | 相机→吸盘 X 偏移（米） | Camera-to-Suction DX (m) |
| camera_to_suction_dy | 相机→吸盘 Y 偏移（米） | Camera-to-Suction DY (m) |
| compensation_dx | 固定偏移补偿 X（米） | Offset Compensation X (m) |
| compensation_dy | 固定偏移补偿 Y（米） | Offset Compensation Y (m) |
| compensation_dz | 固定偏移补偿 Z（米） | Offset Compensation Z (m) |
| compensation_dr | 固定偏移补偿 旋转（度） | Offset Compensation R (°) |
| work_z | 工作高度（米） | Work Height (m) |
| capture_positions | 建图采样点数 | Capture Positions |

### 运动参数（语义依据 `robot/service.py`）

| key | 中文 | English |
|---|---|---|
| hover_clearance | 悬停余量（米） | Hover Clearance (m) |
| pick_press_offset | 下压偏移（米，负值轻压） | Press Offset (m) |
| z_lower_m | Z 轴软下限（米） | Z Lower Limit (m) |
| speed_gear_hover | 接近段速度挡位 | Approach Speed Gear |
| speed_gear_descend | 下降吸/放段速度挡位 | Descend Speed Gear |
| speed_gear_ascend | 抬升段速度挡位 | Ascend Speed Gear |
| speed_gear_travel | 长距移动速度挡位 | Travel Speed Gear |
| speed_gear_calibration | 标定移动速度挡位 | Calibration Speed Gear |

### 视觉

| key | 中文 | English |
|---|---|---|
| vision_backend | 视觉后端 | Vision Backend |
| vision_timeout | 视觉超时（秒） | Vision Timeout (s) |
| image_dir | 图片保存目录 | Image Directory |
| vision_capture_cmd | 拍照命令名 | Capture Command |
| vm_protocol | VM 协议版本 | VM Protocol |

### 语音

| key | 中文 | English |
|---|---|---|
| speech_assets_dir | 语音资源目录 | Speech Assets Directory |

### 任务

| key | 中文 | English |
|---|---|---|
| task_timeout_s | 任务超时（秒） | Task Timeout (s) |

### 日志

| key | 中文 | English |
|---|---|---|
| log_level | 日志级别 | Log Level |
| log_dir | 日志目录 | Log Directory |
| log_ingest_host | 日志接收地址 | Log Ingest Host |
| log_ingest_port | 日志接收端口 | Log Ingest Port |

## 涉及文件

- `src/embodied_agent/gui/frontend/src/components/ConfigPanel.vue`（标签渲染 + tooltip）
- `src/embodied_agent/gui/frontend/src/locales/zh.json`（`configPanel.keys.*`）
- `src/embodied_agent/gui/frontend/src/locales/en.json`（`configPanel.keys.*`）
