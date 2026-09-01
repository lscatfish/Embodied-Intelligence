# issue #1065：/logs/read_before 阻塞 I/O 卸载到线程池

## 变更点

- `src/embodied_agent/gui/api/media.py` `read_logs_before`（`GET /api/logs/read_before`）：
  - 原实现 `async def` 内直接同步调用 `log_reader.read_before(...)`，整文件逐行扫描（读 + `normalize_line` JSON 解析）跑在事件循环线程上，日志文件达数 MB 时停摆事件循环百毫秒~秒级，违反「禁止在事件循环中调用阻塞 I/O」强制规则
  - 改为 `await asyncio.to_thread(log_reader.read_before, ...)` 卸载到线程池，与同模块 `homography_status`（`to_thread(store.load)`）、`color_calibration`（`to_thread(cv2.imread)`）等既有范式对齐；补齐 `import asyncio`
  - `read_before` 纯函数本体、路由签名、`limit` 上限 1000、响应字段（`{"entries": [...]}`）均不变，无新增兜底

## 测试结果

- CI 当前临时关闭，本地跑通等效门禁（对照 `.github/workflows/ci.yml` python job）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：376 files already formatted
  - `uv run ruff check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：All checks passed!
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1731 passed, 21 skipped（127.72s）
- 既有 `test_read_before_time_cursor`（直接调用纯函数）与路由级 `test_read_before_invalid_source_400` 均不受影响

## 遗留

- `read_tail`（`/logs/read`）、`list_log_files`（`/logs/files`）仍有同步磁盘 I/O，不在本票范围；若后续统一治理另开 issue
- #1068 是 `logs/reader.py` 的另一票，单独处理
