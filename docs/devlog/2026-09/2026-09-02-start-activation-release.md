# 2026-09-02 homography/plane start 非会话异常释放激活修复（issue #1063）

## 问题核实结论

issue #1063 为**真问题**（复核确认，含票内三处影响表述修正）：

- `homography_start`/`plane_start`（`src/embodied_agent/gui/api/homography.py`）
  路由层 `hub.activate()` 成功后，`except` 仅覆盖 `MotionBusyError` 与会话错误
  （`HomographySessionError`/`PlaneCalibrationError`）；`await service.start(...)`
  建会话前置的**非会话异常**（机械臂通信异常：`record_anchor` 的
  `await robot.get_pose()` 抛 `ConnectionError`/`RobotCommandError`）直接穿透 →
  FastAPI 500 → hub 激活泄漏。
- 泄漏后果：`session_view() == {"active": False}`（无会话），但 `reconcile` 先查
  宽限（`now - _activated_at < 30s`）再查 liveness probe → 30s 宽限内其他模块
  `activate`/`require` 一律 `MotionBusyError` → 409；30s 后需有人再触发 activate
  才惰性释放。前端仅 toast「HTTP 500」、页面状态显示无活跃会话——现场易误判死锁。
- 违反 #758 已确立的「释放确定性」原则（start 失败须对称清理并重抛）；同文件
  `verticality/session.py:328-340` 与 `placement/session.py:582-607` 服务内
  `except BaseException: teardown + deactivate + raise` 为既有正面范式，homography/
  plane 路由层是全仓唯一没有对称释放的 start。
- 暴露面差异修正：`PlaneCalibrationService.start` 无裸机械臂网络调用（`store.load`
  与 `_load_snapshot` 均为本地文件 I/O），实际触发概率远低于 homography，但同型
  一处一起修（防半修）。

## 实测复现（未修复代码）

- 回归测试注入 `robot.get_pose` 抛 `ConnectionError` → `POST
  /api/calibration/homography/start` 穿透 500，`gui.motion_hub.active ==
  "homography"`（泄漏），后续 `POST /api/motion/activate {module: "debug"}`
  被 409。
- 机制与 #1035 类 asyncio 取消/超时语义误报无关：`except BaseException` 捕获
  `CancelledError`（BaseException 子类）后做**同步**清理（`hub.deactivate()` 无
  await）再原样重抛，已在 Python 3.13 上实测验证（清理必执行、task 保持 cancelled，
  不吞取消）；对客户端断连/超时取消同样释放激活，为本次修复的附带收益。

## 改动

- `src/embodied_agent/gui/api/homography.py`：`homography_start`/`plane_start` 各
  补一条尾部 `except BaseException`——非会话异常时 `if not already_owned:
  hub.deactivate(...)` 后原样 `raise`。单层 try/except 不堆兜底，只补释放、不吞
  异常（该抛就抛）、零 API 契约变化；`already_owned` 幂等重激活不释放；原有
  `MotionBusyError`/会话错误分支行为逐位不变。
- `tests/embodied_agent/vision/test_calibration_api.py`：`session_app` 夹具新增
  `gui._robot` 注入 seam（同 `_robot_state` 先例）；新增两条 L1 回归测试
  `test_start_connection_error_releases_hub_activation`（homography，
  FakeRobot.get_pose 抛 ConnectionError）与
  `test_plane_start_io_error_releases_hub_activation`（plane，store.load IO 错），
  断言请求异常路径后 `motion_hub.active is None` 且 debug 可正常激活不被 409。
  未修复代码上精确红（2 failed），修复后转绿。

## 测试结果

- 定向：`tests/embodied_agent/vision/test_calibration_api.py` 23 passed。
- CI 等效门禁（CI 临时关闭本地兜底，对照 `.github/workflows/ci.yml` python job）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/
    tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：377 files
    already formatted；
  - `uv run ruff check ...`：All checks passed；
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：
    1782 passed, 17 skipped in 98.08s。

## 遗留问题

- 结构迁移（activate/deactivate 下沉到服务 start 内部，仿
  verticality/placement 注入 hub 先例）属里程碑分期项，不随本票做，另开票跟踪。
- #1062（手动 goto 互斥）为独立票，未在本票改动范围内。
