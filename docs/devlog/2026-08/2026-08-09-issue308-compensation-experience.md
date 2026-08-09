# 2026-08-09 补偿经验状态管家（issue #308）

## 背景（母票 #297 候选 1，P0）

放置自动补偿的学习与页面启停长期走「先涂改内存、再写盘」的折中路径：

- 学习入账、层/通道启停、板位姿跟随、清空经验等操作都直接修改服务内部持有的 `ExperienceState`，然后再调 `store.save_state()`。
- 一旦持久化失败，内存已经变成新值、硬盘仍是旧值，两者分叉；后续读路径继续从内存取数，等于把一次失败的写盘静默接受下来。
- 更隐蔽的是 `set_layers` / `reset_experience` 等页面操作与学习入账不在同一把锁内同步：当学习写盘与页面启停交错时，后完成的写盘会覆盖先发生的变更，造成启停标记或经验值的 lost-update（例如页面刚关掉 yaw 通道，下一轮学习入账又把旧标记写回去）。

issue #308 的目标是把补偿经验变成「同一本账」：内存真相与落盘真相任何时刻一致，所有变更原子发布，并发提交序列化。

## 本次修改了哪些文件

源码：

- `src/embodied_agent/calibration/compensation_experience.py`（新增）
- `src/embodied_agent/calibration/compensation.py`
- `src/embodied_agent/calibration/compensation_session.py`
- `src/embodied_agent/gui/api/placement_compensation.py`

测试：

- `tests/agent/test_compensation_experience.py`（新增，11 个 interface 测试）
- `tests/agent/test_compensation_session.py`（新增 provider 热路径失败注入回归，并修剪重复断言）

文档：

- `AGENTS.md`
- 本日志：`docs/devlog/2026-08/2026-08-09-issue308-compensation-experience.md`

## 新增/变更的功能点

### CompensationExperience：补偿经验状态管家

新增 `calibration/compensation_experience.py`，作为补偿经验已发布快照与事务提交的唯一拥有者。

六个具名变更窗口全部共享同一条 `prepare → persist → publish` 铁律与同一把 `asyncio.Lock`：

1. `record_observation(tray_key, deviation, yaw_measured, fingerprints)` —— 学习入账；
2. `set_activation(global_active, tray_active, xy_active, yaw_active)` —— 层/通道启停；
3. `apply_board_follow(transform, observed_anchor)` —— 板位姿跟随；
4. `record_anchor(anchor)` —— 锚点建档；
5. `reset(fingerprints)` —— 清空经验并绑定当前指纹；
6. `reload()` —— 失效链重载（同步读盘并发布）。

`_commit` 是模块内唯一编排持久化的位置：

- 从 `self._state`（当前已发布快照）构造新快照，原快照不可变；
- 调用 `store.save_state(new_state)` 原子写盘并校验；
- 成功后把 `self._state` 指向新快照。

持久化失败时异常直接上抛，旧快照继续生效——热路径 `compensation_provider()` 读到的值与盘上完全一致。

### CompensationEstimator 誊写式入账

`calibration/compensation.py` 中的 `CompensationEstimator` 删除原地 `observe()` 方法，只剩纯函数：

- `observed(tray_key, measured, yaw_measured=True) -> (CompensationEstimator, bool)`：返回全新估计器，本实例一字不动；残差超拒收半径时返回自身与 `False`。
- `rotated(rotation_deg) -> CompensationEstimator`：板绑定跟随用的旋转后新估计器。

全系统不存在「涂改已生效账」的操作，学习只能领新账，由管家持久化成功后一次性发布。

### 会话层写路径全部收编

`PlacementCompensationService` 不再直接持有或修改经验状态：

- 新增 `self._experience = CompensationExperience(store)`；
- 读路径统一走 `self._experience.current`（provider 热路径、锚点读取、报告生成）；
- 写路径六处全部经管家提交：
  - 学习入账 `_place_one()` → `record_observation()`；
  - 层/通道启停 `set_layers()` → `set_activation()`；
  - 清空经验 `reset_experience()` → `reset()`；
  - 锚点建档 `set_board_anchor()` / 会话 finalize → `record_anchor()`；
  - 板位姿跟随 `apply_board_follow()` → `apply_board_follow()`；
  - 失效链重载 `refresh_state()` → `reload()`。

`set_layers()` 与 `reset_experience()` 改为 `async`，持久化移出事件循环（`asyncio.to_thread(self._store.save_state)`）；对应 GUI 路由 `POST /api/compensation/layers` 与 `POST /api/compensation/experience/reset` 均已加 `await`。

### 会话层 provider 热路径失败注入回归

`tests/agent/test_compensation_session.py` 新增 `TestPersistFailureKeepsOldExperience`：

- 先学一轮让经验生效；
- monkeypatch `store.save_state` 抛 `OSError`；
- 再启动新一轮学习，首次入账写盘失败；
- 断言 `compensation_provider("T_RED")` 返回的经验与失败前完全一致。

同时用 replace-don't-layer 思路修剪了会话测试中重复的断言层级。

## 测试结果

- 全量：`uv run pytest tests/ -q` → `1277 passed, 2 skipped`。
- `uv run ruff check src/ tests/`：通过。
- `uv run ruff format --check src/ tests/`：通过。

新增测试覆盖：

- `tests/agent/test_compensation_experience.py`：持久化后发布、旧快照不可变、写盘失败旧快照继续生效、启停写盘失败保留旧标记、reset 保留启停标记、锚点不动估计值、板跟随旋转、reload 外部变更、并发提交无 lost-update，共 11 个。
- `tests/agent/test_compensation_session.py`：学习写盘失败后 provider 热路径仍返回旧经验，1 个。

## 明确边界（issue #308 未触碰）

- 指纹绑定 / 失效链语义未改；
- 补偿经验 schema 维持 v4；
- 补偿数学（双层递推、yaw 口径、世界系施加）未改；
- 层/通道启停语义未改；
- 板位姿跟随对 `WorldState` 的半同步归属仍为 #311 范围，本票只把经验侧提交收编进管家。
