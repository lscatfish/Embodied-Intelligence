# 2026-08-24 issue #758：homography start 运动建立失败的对称清理

## 变更功能点

- **修复悬挂会话窗口（issue #758，存量 bug，#734 双轴评审发现）**：
  `HomographySweepService._start` 先建 `self._session` 再建立运动会话
  （`start_homography()` / `start_placement()`）；后者抛错时已置上的会话无人清理，
  导致后续 start 恒 409（只能 force 强开）、hub liveness 恒判活跃。
  现将两个运动会话建立 await 包入 try/except：异常时调用 `_teardown()` 对称清理
  （会话/游标/运动引用全清），再以 `HomographySessionError("运动会话建立失败：…", 503)`
  重抛——路由层既有 `HomographySessionError` 分支会顺带 deactivate hub 激活，
  释放确定性不依赖 reconcile 宽限。
- `motion_manager is None` 分支原有对称清理（清 session 后抛 503）保持不变。

## 测试

- 新增 `test_start_motion_failure_cleans_session`：`_FlakyPlacementMotionManager`
  （继承共享 testkit 的 `FakeMotionManager`，`start_placement` 首次抛错）驱动回归——
  start 报 503「运动会话建立失败」、`session_view() == {"active": False}`（不悬挂）、
  运动恢复后重试正常开始进 tip 相位。`_make_service` 增加 `motion` 注入参数。
- `uv run ruff check src/ tests/` 通过；`ruff format` 已应用。
- `uv run pytest tests/embodied_agent/calibration/`：**344  passed**（含新用例）。

## 遗留问题

- plane 会话（`plane/session.py`）运动建立先于 `self._session` 赋值，无同款会话
  悬挂窗口；但其 `start_placement` 失败会遗留 `self._motion` 引用（无会话、无锁
  占用，下次 start 覆盖），影响可忽略，未动。
