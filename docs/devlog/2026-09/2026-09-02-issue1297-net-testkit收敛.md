# 2026-09-02 net 测试假 TCP 服务端助手收敛 testkit（issue #1297）

## 变更

- 新建 `tests/embodied_agent/net/tcp_line_testkit.py`，作为 net/agent/vision 测试树假 TCP 行协议服务端的单一实现处：`FakeLineServer` 句柄（生命周期/端口/`async with`；`close()` 取消仍挂起的 handler 任务后再 `wait_closed`，替代调用方手写 `handler_tasks` 清理）、`refused_port()`（拒连端口）、`start_echo_server`（行回显，可选 `hang_command` 挂起持锁 / `drop_first_connection` 首连即断）、`start_delayed_drop_server`、`start_hang_server`（读一行后挂起）、`start_hold_conn_server`（持连接探活，暴露 `held.writer`）。
- 收敛前 `test_tcp_line_client.py` 有 3 处同型探活假服务端 `start_server(lambda r,w: None)`（实为「拿拒连端口」）+ 3 个一问一答助手 `_start_echo`/`_start_slow_echo`/`_start_delayed_drop` + 2 处 `_on_conn`/`_silent`；`test_robot_client.py` 有 `_start_slow_holder` + 2 处探活假服务端 + 恒回 ERROR 的 `_handler`；`test_vm_client.py` 有与 net 同型的 `_on_conn`。现统一经 `tcp_line_testkit`，删除各文件本地副本。
- 与生产侧 `simulator/net/tcp_line_server.py::TcpLineServer`（issue #1101 / PR #1219）镜像对称，本 testkit 额外覆盖故障注入面（挂起/断开时机/对端死亡）。断言仍只走公开接口，不锁私有细节、不降断言敏感度。
- `_hang`（close 打断挂起事务，带 release 事件外部同步）是单处测试专用编排，保留内联；`test_vm_reconnect.py` 走 tools 冒烟服务（threading）非手写 asyncio fake、`tests/simulator/test_sim_cli.py` 探活端口是「验证指定端口可重绑」（语义不同 + 跨域方向），均不在本票范围。
- 跨目录复用经 `sys.path.insert`（沿用 `color_testkit`/`step_testkit` 先例）；更新 `tests/embodied_agent/net/AGENTS.md` 与 `tests/AGENTS.md` 共享 testkit 文件词典。

## 测试

- `uv run ruff check` + `uv run ruff format`：通过。
- 受影响测试 90 例全部通过：`tests/embodied_agent/net/`（27 例，含 deadline 全链）、`test_robot_client.py`、`tests/embodied_agent/vision/vm/`（含 Windows Proactor 持连接探活对端死亡用例，`FakeLineServer.close()` 取消 handler 后 `wait_closed` 不挂死）。

## 遗留

- 无。测试树其余 `asyncio.start_server` 复制面（sim 侧端口验证）已在票面明确排除。
