# 2026-08-01 冒烟服务回放扩展（issue #174）

## 修改文件清单

- `tools/vm_smoke_server/replay.py`（新增）
- `tools/vm_smoke_server/server.py`
- `tools/vm_smoke_server/control.py`
- `tools/vm_smoke_server/README.md`
- `tools/aubo_smoke_server/server.py`
- `tools/aubo_smoke_server/web.py`
- `tools/aubo_smoke_server/state.py`
- `tools/README.md`
- `tests/replay/test_smoke_replay.py`（新增）

## 功能点

全部改动位于 `tools/`，`src/` 零改动。

### VM 冒烟服务端

1. **`replay.py` 回放池装载**：
   - 输入为管线测试集目录，含 `timeline.json` + `photos/`；
   - 照片按 `timeline.json` 的 `capture_event_idx` 升序排列（非文件名序）；
   - 每张照片携带 `waypoint` 点位归属；
   - 引用照片缺失时抛 `FileNotFoundError`。

2. **`server.py` 自定义池扩展**：
   - `PoolImage` 新增可空字段 `waypoint`；
   - 新增 `commit_replay_pool(entries)`，`entries` 为 `(文件名, 点位, 字节)`，顺序即回放序，不再排序；
   - 锁内手工拼状态快照，避免调用 `custom_pool_state` 导致死锁；
   - `custom_pool_state` 的 `items` 增加 `waypoint` 字段。

3. **`control.py` HTTP 接口**：
   - 新增 `POST /pool/replay`，body 为 `{"dataset_dir": "..."}`，返回池状态。

### AUBO 冒烟服务端

1. **`state.py`**：`ArmState` 新增 `command_log`（`deque(maxlen=1000)`）。
2. **`server.py`**：每条指令记录 `{time, command, raw, response}`。
3. **`web.py`**：新增 `GET /api/commands?limit=N&cmd=XXX` 查询接口，支持按指令名过滤、取末 N 条。

## 测试结果

- `tests/replay/test_smoke_replay.py`：**5 passed**（装载顺序、喂图顺序与耗尽 FAILED、缺照片报错、指令日志查询与过滤、环形有界）。
- `tests/replay/` 总计：**24 passed**（= `test_replay_parser.py` 14 + `test_pack4_dataset.py` 5 + `test_smoke_replay.py` 5；即原有 19 + 新增 5，全过）。
- `tests/agent/` 回归：**271 passed**。
- 全量测试：`uv run pytest tests/ -v` → **825 passed, 8 skipped**。

## 遗留问题

1. 点位上下文校验（喂图点位 vs 机械臂当前点位）放到编排层 issue #175/#176 处理。
2. 吸盘世界模型（如物块吸附/释放后的场景变化）尚未实现，留待后续迭代。
