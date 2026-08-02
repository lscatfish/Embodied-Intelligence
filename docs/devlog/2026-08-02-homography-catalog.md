# 2026-08-02 标定层目录重构

## 修改文件

- 新增 `src/embodied_agent/calibration/homography_catalog.py`：标定层目录及不可变聚合视图。
- 修改 `src/embodied_agent/vision/opencv/homography.py`：收窄为纯单应性数学模型。
- 修改 `src/embodied_agent/vision/opencv/backend.py`、`src/embodied_agent/vision/service.py`：消费目录快照并保留用途层零回退语义。
- 修改 `src/embodied_agent/calibration/homography_sweep.py`、`src/embodied_agent/gui/routes.py`：通过目录完成发布、查询、默认层切换、删除与写后热更新。
- 新增 `tests/vision/test_homography_catalog.py`，并迁移 `tests/vision/test_calibration_api.py`、`test_calibration_dataset.py`、`test_detect_colors.py`、`test_homography_calibration.py`、`test_homography_layers.py`、`test_integration_real.py`、`test_multipoint.py`、`test_opencv_smoke.py`、`test_opencv_tracer.py`、`test_review_fixes.py`、`test_selection_evidence.py` 及 `tests/agent/test_agent_flow.py`。
- 对 `tests/agent/test_robot_service.py` 执行 Ruff 导入排序；该文件无行为变更，用于清除完整 Ruff 管线中唯一的既有静态检查问题。
- 更新 `AGENTS.md`、`CONTEXT.md`、`src/embodied_agent/vision/AGENTS.md`、`src/embodied_agent/gui/AGENTS.md`、`docs/design/03-vision.md`、`docs/design/08-gui.md`、`docs/design/coordinate-system.md`。

## 功能变更

- `HomographyCatalog` 成为标定层身份、作用域、用途隔离、默认选择、JSON 持久化、旧格式迁移与热更新通知的唯一拥有者。
- `HomographyModel` 删除层身份、工作高度、文件读写和默认层管理职责，只保留求解与坐标/角度变换。
- `OpenCVDetectBackend` 不再维护扁平 `models/defaults` 字典，改为消费按观测点聚合的目录快照；热更新按观测点整体替换快照。
- GUI 的 HTTP 路径、请求字段、响应字段和磁盘 JSON 格式保持不变；颜色标定与 Homography 标定继续共享视觉热更新入口。
- `target_area_obs` 的 `tray_floor` 与 `tray_block_top` 继续严格隔离，缺用途或缺层时不跨作用域回退。
- 测试改为经 `HomographyCatalog` 和 OpenCV 后端公开接口装配真实标定链路，不保留旧 `HomographyModel.save/load` 兼容测试层。

## 测试结果

- `uv run pytest tests/vision/ -q`：240 通过，2 跳过。
- `uv run pytest tests/vision/test_homography_catalog.py tests/vision/test_homography_layers.py tests/vision/test_calibration_api.py tests/vision/test_service_opencv.py -q`：67 通过。
- `uv run pytest tests/e2e/ -v`：6 通过。
- `uv run pytest tests/replay/test_e2e_replay.py -v`：1 通过；真实 LM Studio replay 实际执行，未跳过。
- `uv run pytest tests/ -q`：893 通过，8 跳过；跳过项为仓库既有条件测试。
- `uv run pytest tests/agent/test_robot_service.py -q`：43 通过。
- `uv run ruff check src/ tests/`：通过。
- `git diff --check`：通过；仅出现未修改的 `deploy/linux/bridge_dist/.env` CRLF/LF 工作区提示。

## 遗留问题与下一步

- 阶段 1 无遗留实现或测试问题。
- 后续进入视觉后端边界收敛时，先基于本阶段后的结构重新扫描，不在本次变更中混入候选 2–4 的实现。
