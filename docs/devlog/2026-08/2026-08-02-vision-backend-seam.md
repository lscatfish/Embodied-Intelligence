# 2026-08-02 视觉后端接缝收敛

## 修改文件

源码：

- `src/embodied_agent/vision/backend.py`
- `src/embodied_agent/vision/service.py`
- `src/embodied_agent/gui/routes.py`
- `src/embodied_agent/agent/tasks/color_recognition_debug.py`

测试：

- `tests/agent/test_agent_flow.py`
- `tests/agent/test_mapping_station_outer.py`
- `tests/vision/test_color_calib_api.py`
- `tests/vision/test_selection_evidence.py`
- `tests/vision/test_service_opencv.py`

文档：

- `src/embodied_agent/vision/AGENTS.md`
- `src/embodied_agent/gui/AGENTS.md`
- `docs/design/03-vision.md`
- `docs/devlog/2026-08/2026-08-02-vision-backend-seam.md`

## 新增与变更

- `vision/backend.py` 只保留由 `VmDetectAdapter` 与 `OpenCVDetectBackend` 两个真实 adapter 实现的 `DetectBackend` 接缝，删除仅有一个 adapter 的 `EvidenceBackend`。
- 删除 `VisionService.evidence_backend`。OpenCV 特有的证据检测、同帧多色检测、运行就绪检查与放置高度解析收进 VisionService 实现内部，业务调用方继续使用 VisionService 高阶接口。
- 新增 `VisionService.color_calibration_available()`，颜色标定入口按当前实际 adapter 接线判断能力，避免仅修改配置但尚未重启接线时误放行。
- 新增 `VisionService.runtime_readiness(required_colors)` 作为颜色识别调试的公开就绪检查入口；OpenCV 模式保留原有标定层与逐色档案检查，VM 模式明确返回 `opencv_backend_required`。
- 颜色标定路由直接使用组合根注入的共享 `DetectionService` 读取档案和查找候选；拍照、标定热更新与模式限制的业务语义不变，REST 契约不变。
- 测试改为通过 VisionService 公开接口和真实 OpenCV adapter 形状验证行为，移除为了满足单 adapter Protocol 而堆叠的无关假方法。
- `purpose` 继续贯穿 `DetectBackend.detect`、OpenCV concrete 证据检测与托盘高阶接口；托盘业务路径仍以 `tray_floor` 解算 XY，并以 `tray_block_top` 的 `anchor_z` 作为放置工作高度，零跨用途回退语义不变。

## 测试结果

- 视觉 + Agent 聚焦测试：274 passed，2 skipped。
- 颜色标定接口测试：8 passed。
- 选择证据测试：3 passed。
- 端到端测试：`uv run pytest tests/e2e/ -q`，6 passed。
- 真实模型回放：`uv run pytest tests/replay/test_e2e_replay.py -v`，1 passed（44.82s）；真实 LM Studio 实际执行，未跳过。
- 全量测试：`uv run pytest tests/ -q`，895 passed，8 skipped，72 warnings（89.56s）。
- Ruff：`uv run ruff check src/ tests/`，All checks passed。
- 差异检查：`git diff --check` 通过；命令提示未修改的 `deploy/linux/bridge_dist/.env` 存在 CRLF/LF 行尾转换，该文件不在本次修改范围内。

## 遗留问题与下一步

- 阶段三的装配映射提取需在阶段二全流程验证通过后单独推进，不混入本次视觉后端接缝改动。
