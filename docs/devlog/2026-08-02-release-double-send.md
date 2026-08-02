# 2026-08-02 吸盘 RELEASE 双发兜底 + 放置异常文案点明吸盘（issue #207）

## 背景

2026-08-02 10:24:40 任务二黄→蓝步骤：`release` 指令层回 OK（736ms）但吸盘物理未释放，黄方块被带走，复测拍到空托盘判"放置异常跳过"；吸盘保持吸附约 5 分钟，最终人工在示教器点 release 解除。同轮前 4 次释放物理均成功 → 间歇性物理层故障。

根因：吸盘控制链路全程"盲发"——PC 侧 `release()` 只发一次 RELEASE 等 OK；Lua 侧 `set_robot_io_status` 写 IO 后 sleep 0.5s 直接回 OK，无回读校验。指令层成功 ≠ 物理层执行，故障静默。

## 修改文件

- `src/embodied_agent/robot/client.py`：`release()` 连发两次 RELEASE（间隔 0.3s，模块常量 `_RELEASE_DOUBLE_SEND_INTERVAL_S`），各自独立等 OK
- `src/embodied_agent/agent/tasks/assembly_task.py`：放置复测失败播报 `{色}方块放置异常，跳过` → `{色}方块放置异常，吸盘可能未释放，请检查`（仅文案，流程不动）
- `tests/agent/test_robot_client.py`：新增 `TestReleaseDoubleSend` 5 用例
- `tests/replay/test_e2e_replay.py`：RELEASE 计数断言 6 → 12（双发后每次 place_at 发 2 条）
- `docs/design/04-robot.md`：命令表补一句 PC 侧双发兜底说明

## release() 语义（与既有单发调用方兼容）

- 两次均 best-effort：第一次失败（RobotCommandError/ConnectionError）仍补发第二次
- 任一次指令层 OK 即返回 True（第二次失败不推翻第一次已确认的状态）
- 两次都失败才抛异常，抛第二次的异常，类型与单发一致

## 测试结果

- 新增用例：真实 TCP 环路断言 exactly 2 条 RELEASE + 均回 OK + 间隔 ~0.3s；mock 传输层覆盖第一次失败仍补发 / 第二次失败仍 True / 双失败抛异常 / ConnectionError 路径
- 全量：889 passed, 0 failed, 8 skipped（含 e2e 回放 pack4 任务二全流程）
- lint：clean

## 遗留（后续票）

- Lua 侧 GRIP/RELEASE 写 IO 后 `get_robot_io_status` 回读校验，不符回 ERR——把物理层失败变成指令层失败（本票未动 Lua）
- 硬件侧排查：真空发生器/电磁阀响应、工具端 24V 供电、接线端子紧固（间歇性故障典型嫌疑）
