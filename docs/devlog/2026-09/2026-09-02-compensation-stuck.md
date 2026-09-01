# 2026-09-02 补偿会话收尾链 I/O 失败卡死 RUNNING 修复（#1033）

## 问题核实结论

issue #1033 复查结论成立，逐点用代码证据核实：

- **出错点 A/B/C（start 锁内 try 外）**：`start_task2()`（机器人任务建立）、`new_session_dir()`（`mkdir(exist_ok=False)`，盘满/权限即抛）、`_persist_marker()` 均在既有 `except BaseException` 回滚段之外——会话已置 RUNNING、hub 已激活，异常直接冒 REST，无任何回滚。
- **出错点 D/E（_finalize）**：`report.txt` 的 `write_text` 与 `clear_session_marker` 失败时 `stage=COMPLETE` 尚未执行；而 `_advance_or_wait()` 在 `_drive_current_round` 的 try/finally 之外，收尾链失败无人 `_abort`。
- **出错点 F（_teardown）**：第一步 `_persist_samples` 失败（盘满）则 marker 清除/hub 释放/`stage=IDLE` 全部跳过——真实盘满最可能命中路径（轮末落盘先炸 → `_abort` → teardown 同盘再炸）。
- **出错点 G（confirm_reset）**：锁内 `_persist_marker` 在 stage 置 RUNNING 之后、无回滚。
- **cancel 泄漏态**：RUNNING 分支只 `_round_finished.wait()`，泄漏态下事件已 set（或被 finally set），立即返回 RUNNING 视图零清理。
- **hub 永久占用**：`motion_hub.reconcile()` 判活唯一判据是 liveness probe（= `is_active()`，RUNNING 恒 True）——hub 不会被自动释放，其他运动模块持续 409，唯一恢复 = 重启后端。

## 修复内容（`src/embodied_agent/calibration/compensation/session.py`）

不加重试/吞错，把失败路径收敛到既有 fail-closed 出口（回滚段/_abort/teardown）：

1. **start()**：锁内 try 起点上移，`start_task2`/precheck/指纹/`new_session_dir`/`_persist_marker` 整体并入既有 `except BaseException` 回滚段（回 IDLE + 释放 hub）。
2. **confirm_reset()**：`_persist_marker` 失败回滚 stage 到 WAITING_RESET（可重试/可取消）。
3. **_drive_current_round()**：`_advance_or_wait()` 挪入 try——轮末收尾失败与轮内失败同走 `_abort`。
4. **_teardown()**：状态机出口（纯内存赋值 + hub deactivate）先行，marker 清除随后，样本落盘（最易失败）放最后、失败在完成清理后自然上抛——对齐 `_abort`「收尾失败不掩盖原错误」先例。
5. **cancel()**：was_running 分支等待后校验 stage 仍 RUNNING（泄漏态）时走收尾路径；收尾体提取为 `_cancel_cleanup()` 单点（RUNNING 泄漏态与 WAITING_RESET 两分支共用）。

行为变化（issue 已声明接受）：WAITING_RESET 分支 marker 写失败从「留 WAITING_RESET」变为经 `_abort` 回 IDLE；`_finalize` 尾部 `record_anchor` 失败（stage 已 COMPLETE 的场景）从「REST 500 + COMPLETE」变为 `_abort` 回 IDLE——状态机更一致（失败即回 IDLE，报告/样本此前已落盘）。

## 测试

- 新增 `TestIoFailureNotStuck` 五用例（`tests/embodied_agent/calibration/test_compensation_session.py`）：start 会话目录失败 / start 机器人任务失败 / 末轮报告写盘失败 / 轮间 marker 写失败 / 外部任务取消泄漏态 cancel——修复前全部红于「stage 卡 running」断言（证伪），修复后全绿。
- 既有语义锁定测试（`test_start_baseline_failure_aborts_cleanly`/`test_cancel_from_waiting_reset`/`test_marker_recovery_after_restart`/`test_learn_save_failure_keeps_provider_on_old_experience`）零改动通过。

## 门禁（CI 临时关闭，本地等效全绿）

- `uv run ruff format --check ...`：376 files already formatted
- `uv run ruff check ...`：All checks passed
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1736 passed, 21 skipped（95s）

## 遗留

- #1038（`_finalize` 同步直写未复用 atomic_io）不在本票范围，未动。

## 评审补充（PR #1254 双轴评审 P2/P3，同日追加）

- **P2 测试缺口闭合**：fix ④（`_teardown` 重排）无变红测试（评审变异 5：还原旧序全绿）。新增 `TestIoFailureNotStuck::test_teardown_persist_failure_still_exits`——取消路径（WAITING_RESET → `_cancel_cleanup` → `_teardown`）注入 `store.save_session_payload` 抛 OSError，断言 stage 仍回 IDLE + hub 释放 + marker 清除，且异常确实上抛（锁「不吞错」）。临时还原旧序（persist 先行）验证测试变红（stage 卡 waiting_reset），还原后变绿。
- **P3 hub 装配收敛**：`compensation_testkit._make_service` 增加 `motion_hub=` 参数并回传 `store`/`manager`/`hub`；`_hub_harness` 与 `test_start_baseline_failure_aborts_cleanly` 两处 hub 装配收敛到 testkit（缺省 None 保持既有调用兼容）。
- 门禁（本地等效全绿）：`test_compensation_session.py` 63 passed（4.91s）；`tests/embodied_agent/ tests/robot_protocol/ -n 4` 1737 passed, 21 skipped（67.62s）；ruff format/check 全绿。
