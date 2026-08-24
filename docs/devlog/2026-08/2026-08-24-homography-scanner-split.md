# 2026-08-24 issue #841：homography SweepPointScanner 拆独立 scanner.py + 错误类下沉 errors.py

## 变更功能点

- **`homography/scanner.py`（新增）**：`SweepPointScanner` 整类自 `sweep.py` 迁入
  （`__init__`/`scan`/`_capture_frame`/`_resolve_tier_steps`/`_measure_tier_jacobian`/
  `_fit_steps_to_frame`/`_capture_detect_block`，docstring 原样），连同私有档步长裁决
  常量 `_FIT_SHRINK`/`_FIT_MAX_SHRINK_ROUNDS`（issue #773）。运行期 imports：
  `asyncio`/`math`/`cv2`/`pathlib.Path`/`dataclasses.replace`/`collections.abc.Callable`，
  `homography.errors`（`HomographySessionError`/`require_robot`）、`homography.capture_utils`
  （`capture_for_session`/`detect_frame`）、`homography.locate`
  （`ROUGH_OFFSET_M`/`FRAME_MARGIN_RATIO`/`auto_grid_steps_mm`/`block_half_extents_px`/
  `solve_pixel_jacobian`）；`DetectionService`/`AppConfig`/`CameraCalibrationSession`/`RobotPose`
  移入 TYPE_CHECKING 块（`from __future__ import annotations` 惰性化，消除扫描协作者对
  sweep 的运行期硬依赖）。
- **`homography/errors.py`（新增）**：`HomographySessionError` 整类（原 sweep.py L116–124）
  与 sweep 私有依赖守卫（L125–132）公开化改名 `require_robot`，sweep/scanner 两用。
- **`homography/sweep.py` 收尾（331 行删减 → 1068 行）**：删除已迁出两节；新增 import
  errors 的 `HomographySessionError`/`require_robot`（全部 raise 点与依赖守卫调用点
  同步改名，全仓 grep 旧私有守卫名零残留）与 scanner 的 `SweepPointScanner`
  （`_build_sequence` 构造点用）；`HomographyStepDeps.scanner` 注解保持字符串形态；
  `__all__` 删除 `"SweepPointScanner"` 保留其余。sweep.py 现只保留会话数据模型 +
  序列步骤 + 服务。
- **消费方更新**：`homography/__init__.py` 的 `HomographySessionError` 改从 `errors` 引；
  `capture_utils.py` 第 44 行 docstring 表述顺带更新。gui api 与既有测试仍
  `from ...sweep import HomographySessionError`——sweep.py 仍从 errors 再导出，路径
  零改动，测试零改动全绿（预期兑现）。

## 测试

- `uv run ruff format src/ tests/` → `uv run ruff check src/ tests/` 干净。
- `uv run pytest tests/ -v` 全量：**2010 passed / 21 skipped / 5 errors**（错误全部为
  `@webgl_gpu` 路径追踪渲染 setup ERROR——本机无 GPU 的既有问题，与本票无关；
  另有 `test_assembly_smoke.py::test_vision_probe_then_business_same_connection` 在
  全量并行下因 GPU 资源竞争偶发 ConnectionError，单独重跑 1 passed 通过，与本票无关）。
- `uv run python -c "import embodied_agent.calibration.homography"` 无循环 import。
- 验收：sweep.py 1068 行 ≤ 1100；全仓 grep 旧私有守卫名（`_` 前缀 `require_robot`
  原形）零残留。

## 遗留问题

- 无。纯移动/改名/路径更新，零语义变化，既有测试断言一字不动。
