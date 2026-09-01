# 2026-09-02 plane/sweep 步骤驱动会话守卫竞态修复（issue #1053）

## 问题核实结论

issue #1053 为**真问题**（#672 期 3 序列引擎迁移引入的并发回归）：

- `plane/session.py` 与 `homography/sweep.py` 的 `prepare_step` / `confirm_step` /
  `skip_step` 三方法把 `session = self._require_session()` 守卫放在
  `async with self._operation_lock:` 之外；`cancel()`（与序列完成收尾）在锁内
  `_teardown()` 会把 `_runner` 置 None。
- 竞态窗口：长操作（touch/扫点/locate）持锁在途 → cancel 排队 → 步骤请求
  到达、**锁外**守卫通过（此刻会话尚在）后排队 → 长操作释放锁 → cancel 获锁
  teardown → 步骤请求获锁 → 对 `None` runner 调用 `confirm_step` →
  `AttributeError`。REST 层（`gui/api/homography.py`）只捕
  `PlaneCalibrationError` / `HomographySessionError`，AttributeError 变 500。
- 与 #1035 类 asyncio 取消语义误报无关：此处不涉及 task 取消/timeout，判据
  只是「锁被占时 `await lock.acquire()` 挂起让出 → 守卫读到过期会话引用」，
  Python 3.13 上依然成立（已在未修复代码上实测复现）。
- git 实证：旧版 `plane_session.py`（`638bb084^`）的 `touch`/`confirm_slots`/
  `confirm_table` 均为锁内守卫；`638bb084`（#672 期 3 PR-B）迁移序列引擎时把
  守卫挪到锁外。同族 `placement` / `verticality` / `compensation` 三服务
  （PR #1254 同思路）均为锁内守卫的正确模式。

## 改动

- `src/embodied_agent/calibration/plane/session.py`：三步骤驱动方法把
  `self._require_session()` 移入 `async with self._operation_lock:` 内首行；
  对外签名与语义不变，串行路径行为逐位不变（锁空闲时 acquire 不让出，
  守卫先后无差别）。
- `src/embodied_agent/calibration/homography/sweep.py`：同款三方法同改
  （issue 复查结论改进方向 2：同一 PR-B 回归的遗留窗口）。
- `tests/embodied_agent/calibration/test_plane_session.py`：新增
  `test_step_request_racing_cancel_returns_business_error`——touch 持锁在途
  （GETPOSE 挂起）→ cancel 排队 → 步骤请求守卫通过后排队 → 放行，断言
  步骤请求收到 `PlaneCalibrationError("未开始平面标定会话")` 业务口径。
- `tests/embodied_agent/calibration/test_homography_cancel.py`：同款
  `test_step_request_racing_cancel_returns_business_error`（复用既有
  `_BlockingVision` 挂起替身），断言 `HomographySessionError` 业务口径。

先证伪后修复：两个新测试在未修复代码上精确复现
`AttributeError: 'NoneType' object has no attribute 'confirm_step'`，修复后转绿。

## 测试结果

- `uv run pytest tests/embodied_agent/calibration/test_plane_session.py tests/embodied_agent/calibration/test_homography_cancel.py -n 0`：29 passed。
- CI 等效门禁（CI 临时关闭本地兜底，对照 `.github/workflows/ci.yml` python job）：
  - `uv run ruff format --check ...`：376 files already formatted。
  - `uv run ruff check ...`：All checks passed。
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：全绿
    （结果见 PR 正文）。

## 遗留问题

无。锁内守卫后 `_require_session` 与 `self._runner` 解引用同临界区，teardown
无法插入，无需额外判空或新锁。
