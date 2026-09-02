# 2026-09-02 comm_failures 闩死探活自愈修复（#1036）

## 变更点

- `net/connection_lifecycle.py`：`probe_shortcut` 冻结分支收窄到持锁语境——连续通信失败达阈值
  后只压过「持锁 + writer 在」的假绿捷径（重连风暴例外保持原语义），空闲（不持锁）一律返回
  `None` 走真实探活。修复前冻结分支先于 `command_busy` 判定，空闲探活也被钉死为 `False`：
  瞬时离线 6~12s 内（真实事务失败 +1、冷却期预检快速失败 +1）即闩死，且全仓唯一清零点是
  事务成功（`note_comm_success`）——空闲系统（无调试页轮询、无任务）无任何自愈路径，
  设备恢复后状态条永久红、探活门控的标定流程（垂直度/放置补偿/放置纠偏）永久 409，
  违背 `docs/design/08-gui.md`「一次成功立即恢复」契约。
- `net/tcp_line_client.py`：`probe()` docstring 同步收窄后的风暴例外语义；空闲探活不冻结，
  冷却过期后首轮真连成功即清零计数自愈（受既有冷却 + 单飞约束，离线时每冷却窗至多一次真连，
  无雪崩）。
- `tests/embodied_agent/net/test_tcp_line_client.py`：新增回归
  `test_probe_self_heals_after_transient_outage_when_idle`（先证伪后修复：修复前该用例在
  「设备恢复 + 冷却过期后 probe() 必须为 True」断言红灯，实测复现零 I/O 冻结）。

## 不做的事（与票面复查结论一致）

- 不在 `connect_succeeded`/`reset_cooldown`/`disconnect` 加清零点：`connect_succeeded` 清零会
  回退 8e9a7dec 的风暴修复（计数在 0/1 震荡永不达阈值，假绿复现）。
- 不加定时衰减、周期强制重探之类兜底层。

## 测试结果

- `uv run pytest tests/embodied_agent/net/test_tcp_line_client.py`：27 passed（含风暴冻结与
  清零恢复两条既有回归，证明持锁语境语义未被改动）。
- CI 等效门禁（CI 临时关闭，本地对照 ci.yml python job）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：377 files already formatted
  - `uv run ruff check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：All checks passed
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1781 passed, 17 skipped（129.95s）

## 遗留问题

- 无。预检快速失败计入 `comm_failures` 的口径保持不变（8e9a7dec 有意为之，探活口径与实况一致）；
  收窄后计数在离线期间随看门狗轮缓慢增长，事务成功即清零，无溢出与语义问题。
