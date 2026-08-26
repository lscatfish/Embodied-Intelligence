# 2026-08-22 #729 + #718：存量 ruff format 收口 与 STOP 文档失实修正

## 修改文件

### #729（chore：3 个存量未格式化文件 ruff format 收口）

- `src/embodied_agent/gui/api/zones.py`
- `tests/embodied_agent/agent/test_robot_client.py`
- `tests/embodied_agent/calibration/test_sweep_reachability.py`

### #718（docs(simulator)：STOP 命令三处文档失实）

- `src/simulator/net/robot_server.py`（模块 docstring）
- `src/simulator/AGENTS.md`（`net/robot_server.py` 文件地图条目）
- `docs/design/04-robot.md`（命令表 STOP 行 + Lua 关键命令处理 STOP 条目）

## 新增/变更的功能点

### #729

仅对上述三个存量未格式化文件执行 `uv run ruff format`（按「不扩散」纪律，不触碰其他文件），
全部为纯格式换行，无语义改动。

### #718

三处失实表述统一改写为 #75 口径：STOP 是**仿真侧扩展命令**（仿真运动可中断故功能成立），
**不属于生产 Agent↔真机协议**；生产客户端 `client.py` 无 STOP（真机 Lua 阻塞式一问一答
无法在运动中接收，发送触发保护性急停）。

- `robot_server.py` docstring：命令集改为「覆盖客户端全部命令（…/GET_MOTION_PROFILES）」，
  STOP 单列为仿真侧扩展命令并注明 #75 与真机不可接收的缘由。
- `simulator/AGENTS.md` 文件地图同款改写。
- `docs/design/04-robot.md` 命令表 STOP 行标注「PC 不再发送（#75），仅仿真侧扩展命令」；
  Lua 侧 `STOP` 处理条目（`pcall(robot_fast_stop)` 属实）补「PC 已不发（#75），仅仿真侧扩展命令」标注。

## 测试结果

- `uv run ruff format --check src/ tests/`：382 files already formatted，全仓干净。
- `uv run ruff check src/ tests/`：All checks passed。
- #729 受影响测试（`test_waypoint_zones.py` + `test_robot_client.py` + `test_sweep_reachability.py`）：55 passed。
- #718 受关联测试（`tests/simulator/test_robot_server.py` + `test_motion_executor.py`）：24 passed。
- 已 grep 确认无测试断言旧 docstring 文案。

## 遗留问题或下一步计划

- 两票各一个独立提交（commit 信息带 issue 号），未 push、未开 PR，待主代理统一收口。
- `docs/design/04-robot.md` 仿真章节（AUBO 离线联调）本就未把 STOP 列入协议超集，无需改动。
