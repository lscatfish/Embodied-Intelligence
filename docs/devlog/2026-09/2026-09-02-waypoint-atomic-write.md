# issue 1030：WaypointManager 持久化为非原子直写，断电位损坏 waypoints.json 后启动无法自愈

## 问题核实结论（真问题，对原票三处修正）

`WaypointManager.save()`（`waypoint.py`）与 `_load` 缺文件分支均为 `Path.write_text` 直写：`open("w")` 先 truncate → write → close（flush 到页缓存即返回，无 fsync、无原子替换）。断电位（truncate 后 / 写入中途 / 仅驻页缓存）可能留下空文件或半截 JSON；文件虽小（约 1KB），但窗口在每次 save 都存在，与写频无关。

启动失败链：`cli.serve()` → `prepare_runtime_config` → `_validate_waypoints` → 损坏文件抛 `RuntimeConfigError("现场配置 JSON 无效")`，此刻 GuiServer 尚未构造，Agent 与 Web GUI 整机拒绝启动（非仅点位功能受损），只能 SSH 手改。

对原票的三处修正（与 owner 复查结论一致）：
1. 「下次启动校验失败且无自愈路径」——自愈路径**本就不该有**（#629 有意设计：损坏当场暴露，绝不静默重建，自动重建 = 静默丢示教数据）。本票成立的核心是违反 AGENTS.md「跨模块原子写一律复用 atomic_io（#282），不得各抄一份」强制条款 + 损坏后果是整机拒绝启动。
2. 写入口实际 10 处调用点（set/create/delete/clear/update_note/set_pinned 六方法，含 gui/api、debug/arm_routes、observation_stations、zones），不止 agent.py 六处。
3. 绕过配置项直接构造 manager 时才裸抛 `JSONDecodeError`；生产路径统一经 `_validate_waypoints` 转译为 `RuntimeConfigError`，以生产口径为准。

附带违规：`_load` 缺文件直写模板（无尾换行）与 `_write_default_waypoints`（带尾换行）字节不一致，同功能两处实现。

## 变更

- `src/embodied_agent/robot/waypoint.py`
  - `save()` → `write_json(self._path, self._waypoints)`（签名与对外语义不变）。
  - `_load` 缺文件分支改调 `_write_default_waypoints`；`_write_default_waypoints` 内部改 `write_json(path, DEFAULT_WAYPOINTS)`，删除手写 `json.dumps + "\n"`——模板双实现收敛为一处，字节统一（sort_keys + 尾换行）。
- `src/embodied_agent/gui/api/agent.py::get_waypoints`
  - 展示顺序锁为「内设位按模板定义序 → 用户自建位随后」，不依赖文件物理键序（原子写固定 sort_keys 后文件键序变字母序，第二启起展示顺序会漂移，前端 ArmMovePanel/CalibrationView 均受影响）。
- 不加损坏自愈/自动重建兜底（保持 #629 语义）；不动 `_validate_waypoints` 与 `_restore_missing_defaults`。
- 文档同步：`robot/AGENTS.md` waypoint.py 条目、`gui/AGENTS.md` `GET /api/waypoints` 契约补原子写与展示顺序条款。

## 测试结果

- 新增证伪测试（先红后绿）：`tests/embodied_agent/agent/test_waypoint.py::TestAtomicPersist`（fresh 模板尾换行可解析、模板双实现字节一致、save 落盘 sort_keys+尾换行、save 后无残留临时文件、损坏文件启动抛错不重建）+ `tests/embodied_agent/gui/test_routes.py`（GET /waypoints 展示顺序锁模板定义序）。
- 门禁（CI 临时关闭，本地按 `.github/workflows/ci.yml` python job 等效）：
  - `uv run ruff format --check ...`：通过（376 files already formatted）
  - `uv run ruff check ...`：通过
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1737 passed, 21 skipped（86s）

## 遗留

- 无。
