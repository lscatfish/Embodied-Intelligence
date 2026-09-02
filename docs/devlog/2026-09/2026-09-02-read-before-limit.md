# 2026-09-02 issue #1296：`read_before` limit≤0 边界收敛（同 #1068 `_tail_lines` 口径）

## 问题核实
- `src/embodied_agent/gui/logs/reader.py::read_before` 用 `deque(maxlen=limit)` 承载
  「仅保留最近 limit 条匹配」：
  - `limit < 0`：`deque(maxlen=-1)` 直接抛 `ValueError: maxlen must be non-negative`；
    REST 层 `api/media.py::read_logs_before` 仅 `min(limit, 1000)` 无下限，负 limit 可直达
    → 500 裸抛。
  - `limit = 0`：`deque(maxlen=0)` append 静默丢弃，返回空列表（行为可接受但未显式声明）。
- 实测证伪：`read_before(limit=-1)` 抛 `ValueError`（约定 0 条）；`limit=0` 静默返回空。
- 与 `_tail_lines` 的 `if n <= 0: return []` 显式短路（#1068，PR #1259）口径不一致，同族边界未收敛。
- 前端 `api.js` 的 `(limit || 500)` 与 `LogViewer.vue` 的 `TAIL_N=500` 保证前端永不下发
  负 limit（limit=0 会被 `||` 抬成 500），触发面是手工/第三方请求。

## 改动
- `reader.py::read_before` 入口加 `if limit <= 0: return []`（语义收敛：limit=0 返回空列表，
  n≥1 行为不变；负数一并短路，不再经 `deque(maxlen=-1)` 抛异常）。REST 层不加下限钳制，
  与 `read_logs`（依赖 `_tail_lines` 守卫）口径一致，整链收敛在函数源头，遵守「禁止过多兜底」。
- 补两个回归测试（走公开接口 `read_before`）：`limit=0` 与 `limit=-1` 均断言返回空且不抛异常，
  先证伪（红）后修复（绿）。

## 测试结果
- `uv run pytest tests/embodied_agent/gui/test_log_viewer.py`：25 passed（新增 2 用例）。
- `uv run pytest tests/embodied_agent/gui/`：347 passed。
- ruff check + format --check：通过。

## 遗留
- 无。
