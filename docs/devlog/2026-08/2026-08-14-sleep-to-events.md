# 2026-08-14 残留 sleep 事件同步化（issue #363，阶段 5）

## 修改文件

- `tests/conftest.py`：新增 `wait_until(predicate, timeout, interval)` fixture（条件轮询同步点，超时抛 TimeoutError）
- `tests/infra/test_wait_until.py`（新增）：wait_until 轻量单测 ×3（条件达成即返回 / 超时抛出 / interval 生效）
- `tests/gui/test_log_viewer.py`：3 个 FileLogTail 测试 + WS end_to_end 测试去固定 sleep
- `tests/agent/test_agent_flow.py`：4 个执行中停止/重置测试的"等任务开跑" sleep(0.1) 改条件等待
- `tests/net/test_tcp_line_client.py`：冷却期真实 sleep(0.35)×3 改可拨时钟 `_expire_cooldown()`；half_open 等待改条件
- `tests/agent/test_robot_client.py`：2 个 shield 语义测试改锁状态事件同步，冒烟 latency 0.3→0.1（仅制造在途窗口，非断言对象）
- `tests/agent/test_placement_session.py`：grace 三测改"定时器任务完成/取消送达/无定时器"显式同步点

## 新增/变更的功能点

- **wait_until 落地形态**：选 fixture 而非模块函数——tests/ 根无 `__init__.py`，跨目录（gui/net/agent）共享只有 conftest 一条通路，fixture 注入免 import 接线，与 `lm_studio_online` 同层同风格。
- 逐处"等的是什么 → 换成什么同步点"：
  - log_viewer ×3：等 tail 推送完成 → `wait_until(消息在 gui.pushed)`（FileLogTail 已有 interval 注入口，保持 0.05 不变）
  - log_viewer WS：等服务监听 → 握手重试 `_connect_when_listening()`（拒连 OSError 短间隔重试）；等处理 → `wait_until(gui.pushed)`
  - agent_flow ×4：等任务开跑 → `wait_until(robot.commands 非空)`（首个命令落 mock 记录 = 任务正卡在 move_delay 慢速运动里）
  - tcp_line_client ×3：等冷却过期 → 拨回 `_connect_failed_at`（只改测试侧记录时刻，不碰超时/冷却语义，ADR 0016）；等 half_open → `wait_until(client.state == "half_open")`
  - robot_client ×2：等事务在途 → `wait_until(_cmd_lock.locked())`；等 shield 事务完成 → `wait_until(not _cmd_lock.locked())`
  - placement_session ×3：等宽限到期取消 → `await _disconnect_task`；等重连取消送达 → `pytest.raises(CancelledError) await timer`；IDLE 忽略 → 断言无定时器（同步路径无副作用可等）
- **move_delay=0.3 保留**（意图核实结论）：delay 本身不是断言对象，但它是"任务卡在慢速运动中"的制造手段——停止/重置必须有执行中的任务可取消；取消即中断该 sleep，零耗时，不削弱语义。
- 豁免未动：`tests/speech/test_loop_watchdog.py` GIL 冻结、真实 TCP 超时 cap 测试。

## 测试结果

- 涉及 6 个文件逐跑全绿；合并连跑 3 轮（133 测/轮）无偶红：15.44s / 16.43s / 15.45s
- 前后对比（xdist，4 文件合并）：104 测 6.40s → 5.29s；单测粒度：tail 三测 0.5s→0.06s，冷却三测各省 0.35s，shield 两测 0.5s→0.15s，grace 三测 ≈0
- 全量 `pytest tests/ -q`：1430 passed, 3 failed（ai_live ×2 + replay e2e ×1）——失败均为 LM Studio 并发 400 的基线既有问题（单跑即过，阶段 6 处理），非本次引入
- `ruff check` / `ruff format --check` 全过

## 遗留问题或下一步

- tcp_line_client 多个冷却测试仍有 ~1.0s 耗时（Windows 拒连端口的真实 connect 行为，改前即存在，属真实连接语义，不在本阶段范围）
- 阶段 6（LM Studio 序列化）由主控另行处理
