# 2026-08-01 托盘高度用途层 + 畸变实测量化半关闭（issue #132 / #142）

> 对应 GitHub issue #132、#142，分支 `fix/132-tray-height-layers`。

## issue #132：托盘相关解算按用途切层

### 机制基石

扫点标定的合成依据是：标记物全程静止、相机纯平移，世界坐标由机械臂恒等式
`world = F + (P_obs − Pᵢ)` 合成。因此**任意高度平面都可用同一流程建层**——
色卡平放槽底 = 托盘底板层；物块放槽里 = 槽内物块顶层。不需要为不同高度写不同算法。

### 两层定义

- `tray_floor`（托盘底板层）：托盘 XY 解算层，`find_tray` / `detect_trays` /
  `confirm_placed` 缺省时按此用途取层。
- `tray_block_top`（槽内物块层）：放置工作高度来源，`TrayObject.z` 覆写为该层
  `anchor_z`，防止 place 的 press 点压到槽底以下。

### 用途指派与消费

- `HomographyModel` 新增 `purpose_layers` 字段（`_meta.json`），提供
  `purpose_layer_name` / `set_purpose_layer` 类方法；`delete_layer` 级联清理指向它的用途指派。
- `OpenCVDetectBackend` 新增 `purpose_layer()` 与 `place_anchor_z()`：
  - `purpose_layer()` 未指派/未加载返回 `None`，调用方回退默认层（= #132 前行为）。
  - `place_anchor_z()` 未指派时回退**默认层** `anchor_z`（= #132 前行为）——不能沿用
    检测层 z：检测层为底板层时那是槽底高度，press 会压到槽底以下把物块怼进托盘
    （code review 规格轴指出的混合态陷阱：只指派底板层时"维持检测层 z"恰恰是这个坑）。
- `VisionService`：
  - `detect_trays` / `detect_trays_with_evidence` 的 `layer` 缺省时按用途指派取 `tray_floor`。
  - `TrayObject.z` 覆写为放置工作高度（槽内物块顶层 `anchor_z`，未指派回退默认层
    `anchor_z`）；显式传层的调试/校核路径不做 z 覆写。
  - VM 后端无层概念，不受影响。
- `EvidenceBackend` 协议同步增加 `purpose_layer` / `place_anchor_z`。

### 标定会话贯通

- `HomographySession` 新增 `purpose` 字段；`HomographySweepService.start` 增加
  `purpose` 参数，未知用途返回 400。
- `finish` 自动把层写入 `_meta.json` 的 `purpose_layers`。
- 会话 `view` 带 `purpose`，前端切页/刷新可恢复显示。

### 前端入口拆分

- 新增 `GET /api/calibration/homography/targets`：每个可标定观察位给一个标准层入口
  (`key="{waypoint}"`)；`target_area_obs` 额外追加两个用途入口
  (`key="{waypoint}:tray_floor"`、`{waypoint}:tray_block_top`)，label 从点位 note 组合。
- `HomographyView.vue` 拍照区下拉从 `/zones` 改为 `/targets`；层列表新增"用途"列；
  `start`/会话恢复携带 `purpose`。
- `api.js` 新增 `homographyTargets()`，`homographyStart` 增加第 7 参 `purpose`。
- `locales/zh.json` / `en.json` 新增 `homography.layerPurpose`。

## issue #142：畸变实测量化半关闭

当前 OpenCV 链路不纠畸变。用真机数据实测后，在工作包络 **r≤980px** 内镜头畸变
低于噪声底：

- 标定残差 0.1px 级，且沿半径方向平坦；
- 边缘 30mm 物块边长测量 29.5~30.2mm，无随半径增大/减小的趋势；
- 静态物边缘重复测量 σ=0.04mm。

结论：**r≤980px 内畸变实测可忽略，超出该范围未测。**
量化评论与原始数据见 GitHub issue #142 评论：
https://github.com/lscatfish/Embodied-Intelligence/issues/142#issuecomment-5146220499

issue 保持 open 半关闭。重开条件：

1. 业务进入 r>1000px 区域；
2. #132 修完复验仍超差；
3. 更换相机/镜头。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/vision/opencv/homography.py` | 用途层枚举/标签、`purpose_layers` 存取、删层级联清理 |
| `src/embodied_agent/vision/opencv/backend.py` | `purpose_layer()` / `place_anchor_z()` 解析 |
| `src/embodied_agent/vision/service.py` | 托盘检测按用途切层、`TrayObject.z` 覆写 |
| `src/embodied_agent/vision/backend.py` | `EvidenceBackend` 协议加 `purpose_layer` / `place_anchor_z` |
| `src/embodied_agent/calibration/homography_sweep.py` | 会话/服务加 `purpose`，finish 自动写用途指派 |
| `src/embodied_agent/gui/routes.py` | 新增 `/targets` 端点、`start` purpose 字段、`/layers` 响应加用途字段 |
| `src/embodied_agent/gui/frontend/src/api.js` | `homographyTargets()`、`homographyStart` 第 7 参 purpose |
| `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` | 下拉改 `/targets`、层列表"用途"列、start/恢复携带 purpose |
| `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json` | `homography.layerPurpose` 文案 |
| `tests/vision/test_homography_layers.py` | 用途层存取/后端解析/删层清理回归 |
| `tests/vision/test_service_opencv.py` | 托盘链路切层 + z 覆写回归 |
| `tests/vision/test_calibration_api.py` | `/targets` 端点、用途全流程、`/layers` 字段回归 |

## 测试结果

- 相关回归测试已覆盖用途层与 API 契约：
  - `tests/vision/test_homography_layers.py`（用途层存取/解析/热更新）
  - `tests/vision/test_service_opencv.py`（托盘切层 + z 覆写）
  - `tests/vision/test_calibration_api.py`（targets 端点、用途全流程）
- 本日志编写时未在本环境重新执行全量 pytest；最终通过情况由主流程/CI 复核。

## 遗留 / 下一步

- [ ] issue #142 保持 open 半关闭，满足重开条件之一时复测畸变。
- [ ] 现场若托盘高度差变化，按同样流程重采 `tray_floor` / `tray_block_top` 两层即可。
