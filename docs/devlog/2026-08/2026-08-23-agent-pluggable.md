# 2026-08-23 agent 域插拔化（#803，收官主线块）

## 背景

母票 #685 第三节绑定行长线解锁收官主线块：agent 编排层 + AI 客户端 + TCP 客户端
热更新面 + 装配执行器的私有面公开化（前序：TCP #779 / 补偿 #787 / speech #790 波 1）。
tests/AGENTS.md 核心纪律 2「断言只走公开接口」：#689 裁决绑定迁移类——锁私有的测试
必须与模块插拔迁移同 PR 改接口断言（规范锚点 4）。

## 修改文件

- `src/embodied_agent/agent/orchestrator.py` — 编排器只读观测面
- `src/embodied_agent/agent/tasks/assembly_task.py` — `_execute_one` → `execute_one`
- `src/embodied_agent/agent/tasks/assembly_step.py` — `_OBS_SKIP_TOLERANCE_M` → `OBS_SKIP_TOLERANCE_M`
- `src/embodied_agent/robot/service.py` — `waypoints` 只读 property
- `src/embodied_agent/ai/client.py` — 只读访问器 + `client_generation` 代数 + `inference_client` 构造注入 + 解析纯函数公开化
- `src/embodied_agent/net/tcp_line_client.py` — `host`/`port`/`timeout` 只读 property
- 测试 10 文件（agent 7 + ai 3）：`._` 私有访问解锁 ~55 处（替身豁免 4 处登记注释）
- `src/embodied_agent/agent/AGENTS.md`、`src/embodied_agent/robot/AGENTS.md` — 接口变化同步

## 新增/变更的功能点

### 生产公开面（行为零变，只加只读/公开名 + 构造注入）

1. **orchestrator.py**：`current_task` 只读 property（`asyncio.Task | None`，docstring 注明
   「只读观测，外部禁止 cancel」）；`completed_tasks` 只读 property（`frozenset(self._done)`
   实时快照）；`mark_task_done(name)` 公开登记（docstring「测试/运维观测辅助，生产路径仅
   `_run_task` 调用」），`_run_task` 内部改调
2. **assembly_task.py**：`_execute_one` → `execute_one(task, total, *, motion)` 改名公开，
   内部调用点同步（7 处测试直调点改公开名）
3. **robot/service.py**：`waypoints` 只读 property（返回注入的 `WaypointManager`，其 get/set 本公开）
4. **ai/client.py**：只读 property `base_url`/`max_tokens`/`temperature`（对齐既有
   `model_name`）+ `client_generation` int（初始 0，`apply_config` 真重建时 +1，与重建条件
   `(base_url, api_key, timeout_s)` 同步）；`_parse_intent`/`_parse_assembly_json` →
   公开 staticmethod `parse_intent`/`parse_assembly_json`（内部调用点同步）；构造
   keyword-only `inference_client=None`（None 自建，测试替身注入缝）
5. **net/tcp_line_client.py**：只读 property `host`/`port`/`timeout`（VmClient/RobotClient 继承即得）
6. **assembly_step.py**：`_OBS_SKIP_TOLERANCE_M` → `OBS_SKIP_TOLERANCE_M`（测试 import 同步）

### 测试改写（~55 处，断言值与行为全保）

- `test_agent_flow.py`：`orch._current_task is None` → `orch.current_task is None`、
  `await orch._current_task` → `await orch.current_task`、`orch._done` 读 → `orch.completed_tasks`、
  `_done.update/add` 预置 → `mark_task_done(...)`；3 处 `robot._vm`（MockRobotClient 替身
  私有）保留并加行内豁免注释（#685 豁免登记）
- `test_config_hot_update.py`：ai 行改只读访问器 + identity 断言改 `client_generation` 不变/递增；
  vm/robot 行改 `host`/`timeout` 只读、`is_connected`/`await connect()` 公开驱动、
  `_writer` 预置种子改 monkeypatch `asyncio.open_connection` 返回 mock (reader, writer)
  + `await client.connect()`（speech `_StickyWS` 先例）；orch 行改 `current_task`
- `test_core_modules.py`：解析直调改公开 staticmethod；`c._client.base_url` 断言改 `c.base_url`
- `test_assembly_position_prior.py`：`ctx.robot._waypoints.get/set` → `ctx.robot.waypoints.get/set`
- `test_assembly_step_order.py` / `test_board_follow.py` / `test_same_color_...`：`runner._execute_one`
  → `runner.execute_one`；`:185` `ctx.robot._waypoints = {}`（RecordingRobot 替身私有）保留加豁免
  注释；`:16` `_OBS_SKIP_TOLERANCE_M` import 改公开名
- ai 三文件：`_make_client` 改构造注入 `inference_client`、`await client._client.close()` →
  `await client.close()`、`_parse_assembly_json` → 公开 staticmethod、`_base_url` 写 → 构造传参

## 测试结果

- 改动文件 ruff format/check 全绿
- 目标 10 文件：151 passed（agent 7 文件 + ai 3 文件）
- 全量 `uv run pytest tests/ -v`：见交付验证

## 遗留问题或下一步计划

- 替身豁免登记 4 处（测试自建替身私有，非生产 `._`，已加行内注释）：
  `test_agent_flow.py` 3 处 `robot._vm`（MockRobotClient）+ `test_assembly_step_order.py:185`
  `ctx.robot._waypoints = {}`（RecordingRobot）
- 不做（登记 #803 评论）：RobotService.waypoints 与 GuiServer.waypoints 双实例统一（cli 组合根
  历史债务）；MockRobotClient.bind_vm() 测试基建；`_extract_content`/`_encode_image`（无锁点）；
  test_agent_wiring 既有豁免（#713）
- 回写 #680 期表、#685 对应行核销；PR 基于 building 新分支，测试通过后加 completed
