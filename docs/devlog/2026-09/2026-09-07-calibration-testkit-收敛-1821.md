# 2026-09-07 calibration 测试卫生 · 跨文件私有装配收敛 testkit（issue #1821）

## 新增/变更功能点

- `calibration_session_testkit.py` 单点归位 sweep 会话装配（自 `test_homography_sweep.py`
  迁入，原 #1811 评审 STD-P2-5 记录为遗留）：
  - `FakeDetection` 检测替身（`BLOCK_XY` 引用随迁改为 `SWEEP_BLOCK_XY`）；
  - `_config` / `_image_file` / `_make_service` / `_run_locate` / `_run_to_review`
    五个装配函数与场景平面常量 `SLOT_FLOOR_TOUCH` / `TABLE_TOUCH` / `BLOCK_HEIGHT`；
  - 新增 `__all__` 显式导出共享面（同 `compensation_testkit` 惯例）。
- `test_homography_sweep.py` 改为从 testkit 导入装配；删除本文件内的迁出定义与随之
  闲置的 import（`SWEEP_WAYPOINTS`/`FakeContext`/`FakeVision`/`FakeWaypoints`/
  `AppConfig`/`CameraModelStore`/`HomographySweepService`/`ZH_TO_EN`/`SOURCE_AREA_OBS`）。
- `test_homography_intrinsics.py` 消除对兄弟测试模块 `test_homography_sweep` 的私有
  符号依赖（本票待办）；`_run_to_review_with_shape` 复用 testkit `_run_locate`，
  去掉本地重复的 locate 推进循环。
- `test_homography_cancel.py` 复用 testkit `_image_file`，删除本地逐字重复实现
  （同一功能禁止重复实现）。
- `calibration/AGENTS.md` 文件词典同步（testkit 条目 + sweep/intrinsics 条目）。

## 测试结果

- `uv run ruff format` / `ruff check`：通过（4 个改动文件）。
- `uv run pytest tests/embodied_agent/calibration/ tests/embodied_agent/gui/test_tool_routes.py
  tests/embodied_agent/vision/test_calibration_api.py -q`：329 passed
  （testkit 全部消费者：sweep/intrinsics/cancel/plane/tool_session + gui tool_routes + vision calibration_api）。
- 全仓扫描确认：`tests/` 下不再存在对 `test_homography_sweep` 的跨文件 import；
  agent（`make_ctx`/`make_motion`）与 vision（`make_reference`/`scene_image`）的跨文件
  共享均为公开符号，不在本票范围；工包 C/D 新增测试未见同类「私有符号跨文件」模式。

## 遗留问题 / 下一步

- 无。合入 final 后 #1811 双轴评审遗留清零（#1821 关闭待合 main）。
