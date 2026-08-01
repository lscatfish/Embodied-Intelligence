# ADR 0002：吸盘 settle 时序放在 Python 侧可配置（而非改 Lua 固定延时）

- **状态**：已接受（#177 修复已落地，commit d8b7969）
- **关联**：issue #177（原 #162）；《改进方案文档》P2-3（settle 接入 GUI 热更新）；CONTEXT.md「架构红线」

## 背景

第 1 包实测事故（diag-177）：第 2 轮任务第 2 步「绿→红」放置段，`release` 已调用并回 OK，但 808ms 中仅有 Lua 端固定 0.5s 盲等；`ascend` 与 release 完成**同毫秒紧接发起（间隔 0ms）**——物理真空未破（无反吹回路残压可维持远超 0.5s），块被带上移、中途掉落场外，随后 `confirm_placed` 失败、任务连锁中止。

机制事实：

- Lua 端 `robot_tcp_server.aubo:629-639`（RELEASE 分支）：断气 → `sleep(SUCTION_RELEASE_DELAY)` → 回 OK；`:32-34` `SUCTION_RELEASE_DELAY = 0.5`，注释自承"**没有真空传感器反馈**"——这 0.5s 是纯盲等。
- Python 侧 `robot/service.py`（修复前 195-196 行）：`await self._client.release()` 后**零间隔**直接 `ascend`。抓取侧同型隐患：grip 完成后同样零间隔 ascend。
- 指令链路本身可靠：日志中 30 次 grip / 34 次 release 全部 OK，26 次 pick_at/place_at 严格 descend→grip/release→ascend 顺序，无一乱序——问题在物理层延迟，不在软件链路。

## 决策

**不改 Lua 固定延时**，在 Python 侧追加可配置 settle：

- `config.py:51-52` 新增 `release_settle_s: float = 1.5`（叠加 Lua 0.5s 共 2.0s）、`grip_settle_s: float = 0.5`（共 1.0s）；
- `robot/service.py:183-184, 199-200`：`pick_at` 的 grip 后、`place_at` 的 release 后按 config settle `asyncio.sleep`（`> 0` 才生效）；
- 回归：`tests/agent/test_robot_service.py::TestSuctionSettle` 3 个时序断言（ascend−release ≥ settle、ascend−grip ≥ settle、默认值覆盖物理延迟，测试注入 0.05s 小值）；e2e 回放全绿（44s，含 12s 真实 settle）。

明确**不引入**"重发 release"类重试——指令链路已被日志证明可靠，重试解决的是不存在的问题。

## 理由

1. **现场可调**：气压/密封特性随吸盘老化与环境变化，settle 是运维参数不是物理常数；改配置文件的门槛远低于改 Lua、重烧固件。
2. **回放/测试可注入 0**：settle 在 Python 侧且 `> 0` 才生效，回放管线与单元测试可注入 0 或小值（如 0.05s），回归不必为每条抓放付真实等待；若 settle 烧死在 Lua 里，测试无法绕过。
3. **Lua 协议不动是架构红线**：硬件/外部接口协议变更会破坏"冒烟 = 现场"等价性（ADR 0001）；且把 0.5 改成更大的 Lua 常量**改变不了盲等本质**（仍无传感器反馈），只是把数字挪了个更难维护的地方。
4. **职责分层正确**：Lua 端 0.5s 保证指令级最小安全间隔；任务级的物理延迟补偿属于业务时序策略，理应放在可配置、可测试、可回归的 Python 侧。

## 后果

**正面**：

- 事故根因消除：release→ascend 间隔从 0ms 变为 ≥ 2.0s（Lua 0.5s + Python 1.5s），覆盖残压泄放的物理延迟；
- 时序不变量落地为自动化断言（TestSuctionSettle），e2e 回放 44s 全绿；
- settle 成为首个"回放可注入 0"的运维参数，为后续同类时序参数（如有）提供了模式。

**代价与遗留**：

- 每步任务时长 +2.0s（6 步约 12s）——用确定的时间换可靠性，可接受；
- settle 值需按吸盘状态现场标定，默认值（1.5/0.5）是按本次事故裕度取的保守值；
- 参数目前不在 GUI 设置页暴露（`to_groups()` 未含 settle 字段），现场调参仍需改配置文件——已列入《改进方案文档》P2-3。
