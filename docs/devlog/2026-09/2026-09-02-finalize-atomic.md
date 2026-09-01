# issue 1038：compensation/session.py _finalize 事件循环内同步非原子直写 report.txt，未复用 atomic_io

## 问题核实结论（真问题，对原票的复核确认）

`PlacementCompensationService._finalize()`（`src/embodied_agent/calibration/compensation/session.py`）
末轮落盘 report.txt 为 `(session_dir / "report.txt").write_text(report, encoding="utf-8")` 直写：
`Path.write_text` = `open("w")` 先 truncate 到 0 → write → close（flush 到页缓存即返回，无 fsync、无原子替换），
全程在事件循环栈上同步执行。

两条违规同时命中：

1. **非原子**：断电/急停切断 PC 的毫秒级窗口（truncate→写→close 无 fsync）会留半截/空 report.txt。
   report.txt 是验证模式会话的验收结论唯一持久化载体（页内 `_last_report`/`verdict_history` 重启即失），
   复盘时验收报告缺失，只能从 samples.json（原子完好）手工重算。
2. **事件循环内阻塞 I/O**：同文件其余 8 处 I/O（`_persist_samples`×2、`_persist_marker`、
   `copy_image`、`new_session_dir`、`layer_fingerprints`×2）全部 `asyncio.to_thread`；
   全仓 grep 证实本处是 `calibration/` 域内唯一的事件循环内同步直写。

均字面命中强制条款：根 AGENTS.md「禁止在事件循环中调用阻塞 I/O」+
`src/embodied_agent/AGENTS.md:11`「跨模块原子写与 marker 一律复用 atomic_io，不得各抄一份」。
`atomic_io.write_text_atomic`（#309 为 `.env` 现场文本引入，`env_edit.py` 先例）正是本场景原语。

对原票表述的两处保留意见（不影响成立）：
- 盘满/权限不是「阻塞放大」，而是 OSError 抛错走既有 `_abort` 显式失败路径；成立主因是纪律孤例 + 验收档案非原子。
- `clear_session_marker()` 是共享原语 `atomic_io.clear_session_marker`（unlink 单 syscall）的正常调用，
  不属「未复用」违规，不在本票扩改面。

## 变更

- `src/embodied_agent/calibration/compensation/session.py`
  - `_finalize` 的 report.txt 直写 → `await asyncio.to_thread(write_text_atomic, session_dir / "report.txt", report)`
    （import `embodied_agent.atomic_io.write_text_atomic`）。
  - 内容（同 utf-8 同字符串）与错误语义（OSError 经 to_thread 原样上抛 → `_abort` → 回 IDLE）不变；
    与 #1254 收尾链顺序（状态机出口先行、marker 清除随后、样本落盘最后）兼容，未动顺序。
  - 不加兜底/重试；`clear_session_marker` 不动。
  - 行尾差异：atomic_io 固定 `newline="\n"`（LF），`Path.write_text` 默认 universal newline
    （Windows 开发机 CRLF）——生产 EAI_BOX（Linux）零差异；测试 read_text 后 `in` 包含断言，零迁移。

- `tests/embodied_agent/calibration/test_compensation_session.py`
  - 新增 `TestFinalizeReportAtomicWrite` 两条回归（走公开接口，复用补偿 testkit，先红后绿）：
    `test_finalize_report_write_uses_atomic_io`（末轮 report.txt 落盘经 `write_text_atomic` 打点，
    证伪前 session 模块无此名字直接 AttributeError 红）、
    `test_finalize_report_write_runs_off_event_loop`（写盘线程 ≠ 事件循环线程）。
  - `TestIoFailureNotStuck::test_finalize_report_write_failure_aborts_to_idle` 注入点从
    monkeypatch `Path.write_text` 改为 monkeypatch `session.write_text_atomic`（修复后
    `write_text_atomic` 走临时文件 open，不再经过 `Path.write_text`）；samples.json
    （store.write_json）不受该 patch 影响，去掉原一次性恢复 hack。

## 测试结果

- 证伪：新增测试在修复前红（`AttributeError: module '...session' has no attribute 'write_text_atomic'`），修复后绿。
- 门禁（CI 临时关闭，本地按 `.github/workflows/ci.yml` python job 等效）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：通过（377 files already formatted）
  - `uv run ruff check ...`：通过
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1782 passed, 17 skipped（92s）
- `test_compensation_session.py` 单文件：65 passed。

## 遗留

- 无。
