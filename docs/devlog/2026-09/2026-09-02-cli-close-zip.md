# 2026-09-02 cli.py _close_runtime 关停收尾 zip(strict) 对齐修复（issue #1020）

## 背景

issue #1020（building 侧静态扫描存疑票，已独立复查确认属实）：`serve()` 内嵌闭包 `_close_runtime` 中
`zip(labels, results, strict=True)` 两侧失配——`labels` 6 项对 `results` 5 项，每次优雅退出必抛
`ValueError: zip() argument 2 is shorter than argument 1`，导致 `embodied-agent serve` 每次正常退出都以
崩溃式 traceback + 退出码 1 收尾，关停失败的 shutdown_error 告警通道也被炸掉。

核实结论（代码证据）：

- `d48fcef7`（#322）引入 `_close_runtime` 时 `labels` 为 5 项字面量 `("健康监控", "机器人", "视觉", "语音", "大模型")`，
  与 `results`（monitor 1 + device 4）严格对齐，`zip(strict=True)` 是刻意的对齐哨兵。
- `a113f5de`（#322 评审跟进）把 `labels` 改为按 `SERVICE_ORDER` 展开：`SERVICE_ORDER` 含 `eai_box` 共 5 项
  （health.py:26），`labels` 变为 6 项；但设备关闭清单（gather 实参）仍是手写 4 项。回归由此引入，
  对齐从「结构保证」退化为「人肉约定」。
- 语义判定：**多的是标签**。`eai_box` 走被动心跳（health.py:109/223 注释明确无描述符、无设备可关），
  本就不该在关停清单里——不是「漏配收尾结果」，而是「标签列表多列了 eai_box」。修复以真实可关组件为准，
  既不是简单删一行凑数，也不补一个无东西可关的 eai_box closer。

## 变更

- `src/embodied_agent/cli.py`：
  - 新增模块级可测函数 `_close_resources(logger, *, close_health_monitor, close_announcer, shutdown_items)`：
    收尾顺序保持原语义（健康监控先关 → 停播报 → 并发关设备），`shutdown_items` 为 `(label, closer)`
    单一来源，`labels` 序列与 `asyncio.gather` 实参均由它派生，`zip(strict=True)` 保留为对齐哨兵；
    单项关闭失败仅记 warning、不抛出。
  - `_close_runtime` 闭包收敛为向 `_close_resources` 传参：设备清单 4 项
    （机器人/视觉/语音/大模型，label 引用 `SERVICE_LABELS`），eai_box 不入清单。
  - 移除不再使用的 `SERVICE_ORDER` import。
- `tests/embodied_agent/infra/test_runtime_shutdown.py`：
  - `test_graceful_exit_closes_all_components_without_error`：走真实退出链路
    `_serve_with_exit_cleanup`，各组件收齐全、无告警、不抛异常（锁定 #1020 回归）。
  - `test_close_resources_device_failure_logs_warning_and_closes_others`：单设备关闭失败 →
    shutdown_error 告警且不抛出，其余照常关闭。
  - `test_close_resources_health_monitor_failure_still_closes_devices`：健康监控关闭失败 →
    告警且不抛出，设备照常关闭。

## 测试结果

CI 临时关闭，本地跑通 CI 等效门禁（对照 .github/workflows/ci.yml python job，全绿）：

- `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：376 files already formatted
- `uv run ruff check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：All checks passed
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：**1734 passed, 21 skipped**（4 条为既有 StarletteDeprecationWarning）

## 遗留

- 收尾清单 membership 与 `SERVICE_ORDER`（含 eai_box）本就是两个概念（可关组件 vs 服务名单），
  关停清单仍为手写 4 项 + label 引用 `SERVICE_LABELS`；若未来 eai_box 出现可关资源，在
  `_close_runtime` 的 `shutdown_items` 中加一行即可，无其他联动。
