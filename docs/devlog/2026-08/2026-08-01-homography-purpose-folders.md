# 2026-08-01 用途层文件夹隔离存储（issue #159）

> 对应 GitHub issue #159，分支 `fix/159-homography-purpose-folders`。
> 本改动取代 #132 的 `_meta.json` 用途指针方案。

## 背景与动机

#132 引入的"用途指派"把 `tray_floor` / `tray_block_top` 作为 `_meta.json` 里的不可见指针：
某一层可能同时被标为多个用途，前台看起来"多个标定目标共享同一参数"，实际却存在
黑户层；缺层时 `place_anchor_z()` 又静默回退默认层，是 #125 撞机事故的同类风险。

#159 改为**用途文件夹隔离存储**：用途 = 子文件夹，物理位置与标签一一对应，
彻底消除指针歧义；同时执行**缺层即报错、零跨用途回退**，把高度错误在检测前暴露。

## 机制变化

### 文件夹隔离契约（`homography.py`）

- 无用途观察位仍平铺：`data/calibration/homography/{waypoint}/{layer}.json`
- 有用途观察位按用途分子文件夹：`data/calibration/homography/{waypoint}/{purpose}/{layer}.json`
- `PURPOSE_WAYPOINTS = {"target_area_obs"}` 从 `routes.py` 移入 `homography.py`，作为存储契约单一事实来源。
- `_meta.json` 的 `purpose_layers` 指针字段退役：
  - 平铺作用域用 `default_layer`
  - 用途作用域用 `purpose_defaults: {purpose: layer}`
- 有用途观察位目录下的平铺旧文件一律无视（不扫描/不列举/不加载）。
- `set_purpose_layer` 方法删除；`purpose_layer_name` 改为"用途文件夹的默认层"。
- `list_layers` / `default_layer_name` / `set_default_layer` / `delete_layer` 全部加 `purpose` 参数；
  `delete_layer` 删空用途文件夹时移除空目录。

### 用途标签写明物理含义

```python
PURPOSE_LABELS = {
    "tray_floor": "托盘底板层（槽底，即物块下表面）",
    "tray_block_top": "槽内物块层（物块上表面）",
}
```

标签即物理平面，现场标定时凭 label 即可确认应该放什么标定对象。

### 缺层即报错，零跨用途回退

- `OpenCVDetectBackend.place_anchor_z` 不再回退默认层，缺 `tray_block_top` 返回 `None`。
- `VisionService._wrap_tray` 在 `place_anchor_z` 为 `None` 时抛 `CalibrationNotReadyError`（`purpose=tray_block_top`）。
- `detect` / `detect_with_evidence` 链路新增 `purpose` 关键字参数；
  `DetectBackend` / `EvidenceBackend` 协议同步增加，`VmDetectAdapter` 忽略该参数。
- `CalibrationNotReadyError` 新增 `purpose` 字段，错误消息含用途标签。
- `runtime_readiness` 对有用途观察位按用途逐条检查（item 新增 `purpose` 字段）。

## API 变化（`gui/routes.py`）

- `GET /api/calibration/homography/targets`
  - 有用途观察位不再下发标准层入口。
  - 当前共 3 项：
    - `source_area_obs` 标准入口（label = note + "（物块上表面）"，后缀由 `STANDARD_TARGET_DESCS` 配置）
    - `target_area_obs:tray_floor`
    - `target_area_obs:tray_block_top`
- `GET /api/calibration/homography/layers`
  - 响应改为按作用域分组：`{"waypoint": ..., "groups": [{"purpose", "purpose_label", "default_layer", "layers": [...]}]}`
  - 层项不再有 `purposes` / `purpose_labels` 字段。
- `GET /api/calibration/homography/status`
  - 有用途观察位返回 `{"calibrated": bool, "purposes": {purpose: {...}}}`
  - `calibrated` 仅当全部用途均有可用层时为 `true`。
- `POST /api/calibration/homography/layers/default` 请求体加 `purpose`。
- `DELETE /api/calibration/homography/layers/{waypoint}/{layer}` 加 `purpose` 查询参数。
- `POST /api/calibration/detect` 请求体加 `purpose`。
- `routes.py` 的 `TRAY_PURPOSE_WAYPOINTS` 常量删除，改用 `homography.PURPOSE_WAYPOINTS`。

## 扫点服务变化（`homography_sweep.py`）

- `finish` 把层存入用途子文件夹（`HomographyModel` 加 `purpose`），不再写用途指派。
- `start` 新增校验：
  - 无用途观察位带 `purpose` → 400
  - 有用途观察位不带 `purpose` → 400

## 前端变化

- `HomographyView.vue` 层列表按文件夹分组展示（每组小标题 = 用途标签），删除"用途"列，无"未分组"区。
- `?waypoint=` 预选兼容裸观察位。
- `CalibrationView.vue` 校核状态聚合用途分组。
- `ColorRecognitionView.vue` readiness 项显示用途作用域。
- `SelectionEvidencePanel.vue` 显示"解算层：purpose/layer"。
- `api.js`：`calibDetect` / `homographySetDefault` / `homographyDeleteLayer` 加 `purpose`。
- `locales` 删除 `homography.layerPurpose` 键。

## 数据模型变化

- `VisionSelectionResult` 新增 `purpose` 字段。
- `color_recognition_debug._selection_dict` 输出加 `purpose`。

## 数据处置（仅用户本机，非代码）

- `data/calibration/homography/target_area_obs/01.json` 移入 `tray_block_top/`。
- `data/waypoints.json` 的 `source_area_obs` / `target_area_obs` note 去掉过期"（待示教）"。

> `data/` 被 `.gitignore` 忽略，不提交。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/vision/opencv/homography.py` | 用途文件夹隔离存储、`purpose_defaults`、缺层零回退、层管理 purpose 参数 |
| `src/embodied_agent/vision/opencv/backend.py` | `place_anchor_z` 零回退、`purpose` 链路、runtime_readiness 按用途检查 |
| `src/embodied_agent/vision/service.py` | `_wrap_tray` 缺 `tray_block_top` 抛 `CalibrationNotReadyError`；detect 链路加 purpose |
| `src/embodied_agent/vision/backend.py` | `DetectBackend` / `EvidenceBackend` 协议加 `purpose` 参数 |
| `src/embodied_agent/vision/vm_adapter.py` | `detect` 签名对齐 `purpose`（VM 忽略） |
| `src/embodied_agent/calibration/homography_sweep.py` | `finish` 存用途子文件夹；`start` 加 purpose 必填/禁带校验 |
| `src/embodied_agent/gui/routes.py` | targets/layers/status/detect/default/delete 契约按 #159 更新 |
| `src/embodied_agent/gui/frontend/src/api.js` | 相关 API 方法加 `purpose` 参数 |
| `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` | 层列表按用途文件夹分组展示 |
| `src/embodied_agent/gui/frontend/src/views/CalibrationView.vue` | 校核状态聚合用途分组 |
| `src/embodied_agent/gui/frontend/src/views/ColorRecognitionView.vue` | readiness 显示用途作用域 |
| `src/embodied_agent/gui/frontend/src/components/SelectionEvidencePanel.vue` | 显示解算层 purpose/layer |
| `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json` | 删除 `homography.layerPurpose` |
| `src/embodied_agent/agent/tasks/color_recognition_debug.py` | `_selection_dict` 输出加 `purpose` |
| `tests/vision/test_homography_layers.py` | `TestPurposeLayers` → `TestPurposeFolders` 等改写 |
| `tests/vision/test_calibration_api.py` | targets 三项断言、finish 落子文件夹全流程、两个新 400 校验 |
| `tests/vision/test_service_opencv.py` | 缺槽内物块层抛 `CalibrationNotReadyError` |
| `tests/agent/test_agent_flow.py` | 适配 #159 契约 |
| `tests/e2e/test_color_recognition_debug_smoke.py` | 标定数据物化到 tmp，tray_floor 缺失时从 tray_block_top 复制 |
| `src/embodied_agent/vision/AGENTS.md` | 按 #159 更新 homography 存储与用途层描述 |
| `src/embodied_agent/gui/AGENTS.md` | 按 #159 更新 targets/layers/status/detect/start/finish 契约描述 |
| `docs/design/08-gui.md` | 按 #159 更新九点标定 API 表与颜色识别预检描述 |
| `docs/devlog/2026-08/2026-08-01-homography-purpose-folders.md` | 本日志 |

## 测试结果

- 全量 pytest：`801 passed, 8 skipped`。
- Playwright 真机页面验证：
  - 建层下拉 3 项（source 标准入口 + target 两个用途入口）；
  - 层列表按 `tray_floor` / `tray_block_top` 分组展示；
  - 有用途观察位目录下的平铺旧文件被无视。

## 遗留 / 下一步

- [ ] 现场需补标 `tray_floor` 层（托盘底板层，槽底）。
- [ ] `tray_block_top` 可由存量 `01.json` 归入对应子文件夹，无需重新扫点。
