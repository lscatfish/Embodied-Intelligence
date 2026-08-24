# 2026-08-24 net 收敛债务：连接生命周期值对象化 + 探活谓词提取（#776）

## 背景

#774（TCP 行客户端接口化）迁移前扫描发现的结构债务（先例：#704 标定域收敛债务），
前置 #774 公开面已落地（锁点全走公开接口），本 PR 做保守重构、行为零变化：

1. 连接生命周期状态散落 7+ 字段无值对象——正中仓库纪律「同一状态多处拆装要给状态一个值对象」
2. `asyncio.current_task()._conn_writer` 属性 hack（带 `type: ignore` 绕类型系统）
3. `probe()` 捷径判定内嵌 I/O 方法（直读 `_cmd_lock.locked()` 等）

## 修改文件

- `src/embodied_agent/net/connection_lifecycle.py` — **新增** `ConnectionLifecycle` 值对象
- `src/embodied_agent/net/tcp_line_client.py` — 字段收敛、去 hack、probe 谓词化
- `src/embodied_agent/AGENTS.md` — net 条目补 connection_lifecycle.py 行

## 新增/变更的功能点

### `ConnectionLifecycle` 值对象（纯状态，无 I/O）

原散落在 `TcpLineClient.__init__` 的 7 个字段（`_connect_failed_at`/`_connect_in_progress`/
`_connect_task`/`_connection_generation`/`_closed`/`_consecutive_comm_failures`/`_state`）
收敛为单一值对象：

- 只读面：`state`/`closed`/`cooldown_active`/`in_progress`/`comm_failures`
- 迁移经命名方法：`begin_connect`（半开判定 + 单飞登记 + 代次快照）/`end_connect`/
  `connect_voided`/`connect_succeeded`/`connect_failed`/`invalidate_connection`（代次 +1）/
  `settle_after_close`/`reset_cooldown`/`mark_disconnected`/`mark_closing`/`mark_closed`/
  `start_cooldown`/`note_comm_failure`/`note_comm_success`
- 判定为纯谓词（决策与 I/O 分离）：`blocked_reason(has_connection=)`、
  `probe_shortcut(command_busy=, is_connected=, offline_failures=)`（返回 None 才真探活）

### tcp_line_client.py 重构（公开面零变化）

- `__init__` 7 字段 → `self._lifecycle = ConnectionLifecycle(...)`；`state`/
  `consecutive_comm_failures` 只读属性、`connect_blocked_reason`/`reset_cooldown` 改为委托
- 去 `current_task()._conn_writer` hack：`send_command` 锁内显式捕获 `writer` 局部变量，
  `_close_conn_if_current(writer)` 按身份比较做代次校验，`type: ignore` 消除
- `probe()` 捷径判定提取为 `probe_shortcut` 纯谓词，I/O 路径只在谓词返回 None 时执行

## 测试结果

- `uv run ruff check src/ tests/` + `ruff format --check`：全绿
- `tests/embodied_agent/net/` 26 通过；消费方 `test_robot_client.py` +
  `test_config_hot_update.py` + `vision/vm/` 50 通过
- `tests/embodied_agent` 全量：1652 passed, 21 skipped（skip 为已登记的环境在线性守卫）

## 遗留问题 / 下一步

- 无；验收锚点 #680 规范第 8 节，net 域存量债务清零
