# 2026-08-23 TCP 行客户端重连机制接口化（#774）

## 背景

tests/AGENTS.md 核心纪律 2「断言只走公开接口」：#685 登记的两个测试文件
（`tests/embodied_agent/net/test_tcp_line_client.py`、`tests/embodied_agent/agent/test_robot_client.py`）
锁死了 `TcpLineClient` 约 78 处私有细节。本 PR 随「接口化迁移」同 PR 解锁（规范锚点 4）。

生产侧仅一个基类 `TcpLineClient`（`src/embodied_agent/net/tcp_line_client.py`）+ 子类
`RobotClient`（`src/embodied_agent/robot/client.py`）、`VmClient`（`src/embodied_agent/vision/vm/client.py`）。
下游消费方全部只走 `probe()/is_connected/state/apply_config` 公开面，签名不动即不受牵动。

## 修改文件

- `src/embodied_agent/net/tcp_line_client.py` — 基类接口化
- `src/embodied_agent/robot/client.py` — RobotClient 钩子/薄包装改名
- `src/embodied_agent/vision/vm/client.py` — VmClient 钩子改名、`send_raw` → `send_command`
- `tests/embodied_agent/net/test_tcp_line_client.py` — 52 处私有访问解锁
- `tests/embodied_agent/agent/test_robot_client.py` — 26 处私有访问解锁
- `tests/embodied_agent/vision/vm/test_vm_client.py`、`test_vm_reconnect.py` — `send_raw` 改名衔接（注释/调用点）
- `src/embodied_agent/AGENTS.md` — net 条目补公开契约/子类扩展契约描述

## 新增/变更的功能点

### 基类公开化（语义零变化，只改可见性/命名）

- `_open` → `open(timeout=None)`；`RobotClient.establish`、`VmClient.connect` 内部改调 `open()`
- `_send_locked` → `send_command(cmd, *, timeout=None)`；RobotClient/VmClient 薄包装与 `_probe_transact` 改调
- `_clear_cooldown` → `reset_cooldown()`；`disconnect`/两子类 `apply_config` 改调
- `_connect_blocked_reason` → 公开只读纯查询 `connect_blocked_reason()`
- 子类扩展钩子去下划线：`_probe_command`→`probe_command`、`_probe_ok`→`probe_ok`、
  `_parse_response`→`parse_response`、`_DELIMITER`→`DELIMITER`

### 新增只读访问器

- `command_busy`（= 命令锁占用，替代测试读 `_cmd_lock`）
- `consecutive_comm_failures`（只读 property，暴露连续通信失败计数）

### 构造注入点（对齐 11 号 3.2 依赖经构造注入；生产默认值不变）

- `clock: Callable[[], float] = time.monotonic`——替换内部所有裸 `time.monotonic()` 读取
  （冷却计时与 deadline 数学），测试注入可拨时钟推进时间越过冷却
- 调参统一挂点：`_PROBE_OFFLINE_FAILURES` 由模块常量改为类属性，与
  `_CONNECT_COOLDOWN_S`/`_PROBE_TIMEOUT_S` 一致；三者提供可选构造参数覆盖
  （`probe_timeout_s`/`cooldown_s`/`probe_offline_failures`），类属性本体保留为默认值来源

### 保持私有不动

`_transact_line`（并入 `send_command` 内部独占）、`_do_transact`、`_close_conn_if_current`、
`_reader/_writer/_connect_task/_connection_generation/_closed/_state/_host/_port/_timeout/_logger`。

### 子类

- `RobotClient`：删掉纯透传的 `_send_command` 薄包装（直接继承基类 `send_command`）；
  `_send_and_expect_ok` → `send_and_expect_ok`；`_send_motion` 保持内部；钩子改名跟随
- `VmClient`：`send_raw` → `send_command`（保留 `@logged("vm", level="debug")` 覆盖基类）；
  钩子改名跟随

## 测试解锁（两文件生产 `._` 私有访问归零）

- `test_tcp_line_client.py`：`open`/`send_command`/`reset_cooldown`/`connect_blocked_reason` 公开调用；
  `_transact_line` 裸行事务并入 `send_command` 契约（`TestTransactLine` → `TestSendCommand`）；
  `_cmd_lock` async-with 模拟持锁 → 慢响应真实服务端（`_start_slow_echo`）让事务真实持锁、
  `command_busy` 断言；`_FastCoolClient` 改构造参数 `cooldown_s=0.3`；`_expire_cooldown`
  改注入 `_FakeClock` 推进时间；`_consecutive_comm_failures` 预置改经真实失败路径
  （`_start_storm_echo`：首连即断积累失败、恢复后回显）；`_connect_in_progress` 写改
  monkeypatch `asyncio.open_connection` 挂起
- `test_robot_client.py`：`send_and_expect_ok`/`send_command` 公开 mock/断言；
  `command_busy` 断言；持锁探活用慢服务端真实持锁；卡重连探活用挂起 `open_connection`

## 测试结果

- 改动文件 ruff format/check 全绿
- `test_tcp_line_client.py` + `test_robot_client.py`：44 passed
- `test_vm_client.py` + `test_vm_reconnect.py`：11 passed
- 全量 `uv run pytest tests/ -v`：见交付验证

## 遗留问题或下一步计划

- 白名单外小改：`tests/embodied_agent/vision/vm/` 两文件因 `send_raw` → `send_command`
  改名做衔接（计划明确「全仓 grep send_raw 调用点统一改」），已列入交付报告偏离清单
- 不做（另票 #776）：`ConnectionLifecycle` 值对象化、`asyncio.current_task()._conn_writer` hack、
  `probe()` 捷径纯谓词提取、冷却/半开/探活语义与错误文案与默认参数值变更
- `tests/embodied_agent/infra/test_logging.py` 的 `send_raw` 是无关的语音 fake，未动
