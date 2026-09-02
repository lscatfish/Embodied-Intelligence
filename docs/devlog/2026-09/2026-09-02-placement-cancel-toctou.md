# 2026-09-02 placement cancel 锁外分流判定 TOCTOU 修复（issue #1045）

## 问题核实结论

issue #1045 为**真问题**（#672 期 3 PR-C `312f268b` 迁移序列引擎引入的回归，
复查结论属实）：

- `cancel()` 在锁外判定 `_automatic_running()`（三条件：`lifecycle is RUNNING`
  且 `_runner is not None` 且 `_runner.current_id == "automatic"`）；为假则取锁
  走 `_safe_cancel()`。
- `start()` 锁内先置 `lifecycle=RUNNING`，随后 `await
  self._motion_manager.start_placement()`（`MotionManager.start_placement` 含
  `await asyncio.to_thread(repository.load)` 真实挂起点），三行之后才建
  `_runner`——「RUNNING 已置、_runner 未建」的窗口内 cancel 判定必为 False，
  误入安全取消通道。
- 该通道获锁后把会话收成 idle（清 marker、置 `_runner=None`、归还 gate），但
  `_cancel_requested` 从未置位，start 锁外驱动的自动编排全检查点放行，在
  「UI 已显示取消」的状态下自主跑完吸块-搬运-贴近全程（幽灵编排），且编排内
  `persist_marker` 因 lifecycle 已被改为 IDLE 产出 `{stage:"idle", held:true}`
  磁盘残留（重启进假恢复态）。
- 机制与 #1035 类 asyncio 取消/超时语义误报无关：不涉及 task 取消，判据只是
  「await 挂起让出 + Lock FIFO 唤醒进 ready 队列不立即切换」，Python 3.13
  成立——已在未修复代码上实测复现（一次性脚本 + 回归测试双证伪）。

## 实测复现（未修复代码）

`start_placement` 受控挂起注入窗口 cancel，放行后观测：

- cancel 返回 `{stage: idle}`，同时 `motion.calls = ['source_obs', 'pick',
  'target_obs', 'hover', 'approach']`（编排全程自主执行）；
- start 正常返回 `{stage: idle, step: manual, held: true}` 自相矛盾视图；
- marker 残留 `{stage: 'idle', held: True, ...}`。

## 改动

- `src/embodied_agent/calibration/placement/session.py`：`cancel()` 的
  自动编排/安全取消分流判定移入 `async with self._lock` 内（同仓先例
  PR #1256 锁内守卫范式）。获锁时 start 必已建好或已回滚 `_runner`（其建立
  与回滚都在 start 持锁段内完成），判定无 TOCTOU 空窗。协作分支锁内只置
  `_cancel_requested`、释放锁后再 `await self._automatic_finished.wait()`——
  编排路径与 start 收尾均不取 `self._lock`，无死锁也不长期持锁。对外签名与
  串行路径语义不变。
- `tests/embodied_agent/calibration/test_placement_session.py`：新增
  `test_cancel_during_start_window_waits_cooperative_exit`——`start_placement`
  受控挂起制造「RUNNING 已置、_runner 未建」锁内窗口，注入并发 cancel，断言
  编排在首个原子动作后的检查点协作退出（无 pick/搬运指令）、终态 idle 一致、
  无假 marker 残留、gate 归还。未修复代码上精确红（`DID NOT RAISE`），修复后
  转绿（0.82s）。

## 测试结果

- 定向：`tests/embodied_agent/calibration/test_placement_session.py` 48 passed；
  `tests/embodied_agent/gui/test_placement_correction_routes.py` +
  `tests/embodied_agent/calibration/test_placement_correction.py` 12 passed。
- CI 等效门禁（CI 临时关闭本地兜底，对照 `.github/workflows/ci.yml` python job）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/
    tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：376 files
    already formatted；
  - `uv run ruff check ...`：All checks passed；
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：
    1732 passed, 21 skipped in 120.71s。

## 遗留问题

issue 复查结论提到的伴生点（start 外层 except 的锁外 `_safe_cancel()` 与
cancel 锁内路径理论上可并发双跑）为旧实现同位同构、非本回归新引入，且窗口
修复后触发面大幅收窄，不在本票最小改动范围；如需收口另开子票。
