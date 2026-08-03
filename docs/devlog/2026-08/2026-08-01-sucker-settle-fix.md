# 2026-08-01 吸盘时序 settle 修复（issue #162/#177）

## 修改文件清单

- `src/embodied_agent/config.py`
- `src/embodied_agent/robot/service.py`
- `tests/agent/test_robot_service.py`

## 功能点

修复第 1 包实测中 `place_at` 的 `release` 完成与 `ascend` 发起间隔 0ms 导致的物理真空未泄问题：吸盘带物块上移、空中掉落，后续任务连锁崩溃。Lua 端仅 0.5s 盲等、无真空传感器反馈，因此在 Python 侧追加可配置的 settle 等待。

1. **`config.py` 新增吸盘时序参数**：
   - `release_settle_s = 1.5`：release 完成后到 ascend 的等待（秒，叠加 Lua 端 0.5s 盲等共 2.0s）。
   - `grip_settle_s = 0.5`：grip 完成后到 ascend 的等待（秒，叠加 Lua 端 0.5s 盲等共 1.0s）。

2. **`service.py` 在动作后插入条件等待**：
   - `pick_at` 的 `grip()` 完成后，若 `grip_settle_s > 0` 则 `asyncio.sleep`。
   - `place_at` 的 `release()` 完成后，若 `release_settle_s > 0` 则 `asyncio.sleep`。

3. **`tests/agent/test_robot_service.py` 新增 `TestSuctionSettle`**：
   - `test_place_at_waits_release_settle_before_ascend`
   - `test_pick_at_waits_grip_settle_before_ascend`
   - `test_settle_defaults_cover_physical_delay`

## 测试结果

- `tests/agent/test_robot_service.py`：**43 passed**（含新增 `TestSuctionSettle` 3 个时序回归）。
- e2e 回放 `tests/replay/test_e2e_replay.py`：**passed**（44s，含 12s 真实 settle）。
- 全量测试：`uv run pytest tests/ -v` → **829 passed, 8 skipped**。

## 遗留问题

1. `release_settle_s` / `grip_settle_s` 尚未接入 GUI 热更新面板；当前通过修改 `.env` 或默认值生效。
2. 诊断附带发现 `confirm_placed` 与托盘检测共用检测器存在双向误判风险，列为另立 ticket 候选。
