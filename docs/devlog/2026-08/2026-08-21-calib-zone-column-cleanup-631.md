# 标定页拍照区 per-zone 标定列退役（issue #631 收尾）

## 背景

issue #631 追问会话第二回合确认的真残留：#590 全局相机模型后，`CalibrationView` 拍照区每行仍渲染"✅N层/❌未标定"链接跳 `/homography?waypoint=xxx`——该 query 参数新页面不读（死链），且 `homographyStatus` 已改返全局模型结构，per-zone 状态恒为"未标定"，纯属误导性残留。运行日志实证旧页面经 `waypoint` 入参把标定搬去错误观察位的故障（01:54 会话：块在 (-572.5,-297.8)，旧界面下拉传 `source_area_obs`，臂离块 40cm 扫点 27 点全废）。

用户裁决：start 接口的 `waypoint`/`table_waypoint` 入参**保留**（后续"吸盘抬到标定位 + 算法把块拉到视觉中心"方案要复用）；anchor 近距硬闸**不加**（过度工程化，扫不到直接取消即可，取消已在点间安全打断）；拍照区标定列**删除**。

## 修改文件

- `src/embodied_agent/gui/frontend/src/views/CalibrationView.vue`：删拍照区"标定状态"列（表头 + 单元格）、`homoStatus`/`calibState`/`goHomography`/`loadHomoStatus` 死代码与 `.calib-link` 样式。
- `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json`：删 `calib.colCalib`/`layerCount`/`uncalibrated`/`noCalibNeeded` 四个死键。
- `src/embodied_agent/gui/frontend/dist/`：重建入库（新 PR 规则）。
- `src/embodied_agent/gui/AGENTS.md`：标注拍照区无 per-zone 标定列、`needs_calibration` 保留原因。

## 明确不做（用户裁决）

- 后端 `HomographyStartRequest` 的 `waypoint`/`table_waypoint` 保持现状——新前端只传默认值（托盘观察位扫点/槽底 + 源区观察位台面帧），入参留给后续"块拉到视觉中心"方案复用。
- 不加 anchor-观察位近距校验：扫不到即取消；已核验 `cancel()` 拿操作锁等在途单点原子动作完成后丢弃会话（`homography_sweep.py:661`），点间打断安全，01:54 会话日志实证取消干净。
- `/api/zones` 的 `needs_calibration` 与其测试保留：颜色标定页（`ColorCalibView.vue:162`）仍在消费。

## 测试结果

- 前端 `npm test`：26/26 通过（无引用已删列的测试，前端测试目录本无 CalibrationView 用例）。
- `npm run build`：成功，dist 重建并随本 PR 入库。
- 后端 `pytest tests/embodied_agent/gui/test_homography_frontend_contract.py tests/embodied_agent/gui/test_waypoint_zones.py`：14/14 通过。

## 遗留问题 / 下一步

- 现场使用新页面（硬刷新）后，标定流程：anchor（块在托盘槽）→ 自动回托盘观察位扫点 → 复核 → finish（求解+拍槽底）→ 把块挪源区台面点"确认台面帧"发布。
- 用户后续可能的增强：开始标定时吸盘自动抬到标定位 + 算法把块拉到视觉中心（复用现有 `waypoint` 入参面）。
