# 2026-08-24 plane 域独立 collector/errors（issue #842）

## 背景

`plane/session.py` 长期混装三类职责：会话值对象/序列步骤/服务、阶段采样协作者
（`PlaneSampleCollector` + `SLOT_COLORS`）、会话业务错误类（`PlaneCalibrationError`）。
单文件体积偏大（拆分前约 800 行），且与 homography `SweepPointScanner` 先例不符——
采样协作者独立成件更利于按文件面拆分评审与复用。本票为纯移动/改名/路径更新，
零语义变化，既有测试断言一字不动。

## 修改文件

### 生产代码

- `calibration/plane/errors.py`（新增） — `PlaneCalibrationError` 自 `plane/session`
  下沉独立成件（docstring/构造签名原样，status_code + detail 保持 API 契约）；
  session.py 与 collector.py 各 raise 点均改从本模块引用，行为不变。
- `calibration/plane/collector.py`（新增） — `SLOT_COLORS`（阶段 A 全六色槽印刷）
  与 `PlaneSampleCollector` 整类自 `plane/session` 迁入（`__init__`/`touch`/`capture`
  `/grid_sweep`/`_estimate_color`/`_grid_center`/`_capture_and_account`，docstring 原样）；
  运行期依赖（asyncio/cv2/Path/replace/Callable/capture_utils/backend/touch_estimate/
  colors/waypoint_names）与 TYPE_CHECKING（AppConfig/DetectionService/
  PlaneCalibrationSession/RobotPose）随迁，`from __future__ import annotations` 惰性化。
- `calibration/plane/session.py` — 删除 `SLOT_COLORS`、`PlaneCalibrationError` 类、
  `PlaneSampleCollector` 整类；新增 `...plane.collector` / `...plane.errors` 导入；
  `PlaneStepDeps.collector` 字符串注解零改动；`__all__` 移除 `PlaneSampleCollector` 与
  `SLOT_COLORS`，其余保留（`PlaneCalibrationError` 仍在 session 再导出，gui 路由/测试
  经旧路径直引不受影响）。
- `calibration/plane/__init__.py` — `PlaneCalibrationError` 改从 `plane.errors` 引，
  其余不变。

### 文档

- `calibration/AGENTS.md`：plane 条目补 `collector.py` 与 `errors.py` 两行；
  `session.py` 描述收窄为「会话值对象 + 两步骤 + 服务」，采样实现细节移交 collector 条目。

### 测试

- 零改动。`test_plane_session.py` / `test_motion_control_routes.py` 经
  `plane.session` 直引 `PlaneCalibrationError`——session 侧保留再导出，断言一字不动即全绿。

## 测试结果

- 全量 pytest passed / skipped（webgl_gpu 用例 setup ERROR 为环境既有问题，与本票无关）；
- ruff format/check 干净；应用真实导入路径（homography 先行）无环；plane-first 全新解释器存在
  building 既有循环 import（plane.session ↔ homography.sweep，issue #853），本票未加深；
- session.py 拆后约 610 行（验收线 ≤650）。

## 遗留

- 无。`gui/api/motion_control.py` 消费的 `is_valid_jog_step_mm`/步长常量仍在
  session.py，未随采样器移动（本票不涉及）。
