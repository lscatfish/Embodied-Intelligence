# 2026-08-20 robot_server 运动命令强制携带挡位（issue #587）

## 背景

Agent 侧所有运动命令统一走 `robot/client.py::_send_motion`，恒定追加挡位字段
`f"{args},{gear}"`（第 97-100 行）；全部调用方（motion/flows/*、robot/service.py）
均显式传 `speed_gear`，**无任何业务发送无挡位命令**。仿真器 `_parse_motion` 的
"无挡位 → 默认 MEDIUM"分支无业务消费者，属死兼容，按"少兼容"纪律删除。

## 修改文件

- `src/simulator/net/robot_server.py`
- `tests/simulator/test_robot_server.py`

## 功能点

1. **`SimRobotTcpServer._parse_motion` 严格化**：删除"参数个数恰为 expected（无挡位）
   默认 MEDIUM"分支，只接受 `expected + 1` 个参数（末位挡位字段）；参数个数不符
   一律 `BAD_ARGS`。docstring 同步改为"运动命令必须携带挡位字段（末位），无挡位报
   BAD_ARGS"。
2. **`normalize_speed_gear` 导入确认**：严格分支仍使用（`BAD_SPEED_GEAR` 映射），
   导入保留。
3. **残留清理确认**：全文件仅 `_parse_motion` 一处引用"无挡位默认 MEDIUM"语义，
   已随 docstring 一并清理；`web/app.py`、`panel_logic.js` 的"默认 MEDIUM"是面板
   点动默认挡位参数（前端语义），与"无挡位运动命令"无关，未改动。
4. **评审收敛（minor）**：模块 docstring 错误映射处补注记——无挡位运动命令一律
   BAD_ARGS，严格于真机宽容行为（AUBO Lua 侧 DEFAULT_SPEED_GEAR=MEDIUM 兜底），
   属 issue #587 定案的有意偏离，避免"全真协议"措辞误导调试者。

## 测试

- `tests/simulator/test_robot_server.py::test_bad_args_and_bad_gear` 扩展断言：
  - `MOVEJ,0.1,0.2,0.3,0,1,0,0`（7 位姿数值、无挡位）→ `BAD_ARGS`
  - `DESCEND,0.1`（无挡位）→ `BAD_ARGS`
  - `DESCEND,abc,FAST`（个数对 + 挡位合法 + 数值非法）→ `BAD_ARGS`
    （严格化后 `DESCEND,abc` 改走"个数错"分支，原 float 解析错误分支由
    `DESCEND,abc,FAST` 承接覆盖，保持断言敏感度不降低）
  - 既有断言全部保留且仍成立（`MOVEJ,1,2,3`/`DESCEND,abc` → BAD_ARGS、
    `DESCEND,0.1,TURBO` → BAD_SPEED_GEAR、`FOO` → UNKNOWN_CMD、空行 → EMPTY）
- grep 全测试确认：无任何测试依赖"无挡位 → MEDIUM"成功路径（成功运动命令一律经
  `RobotClient` 方法，恒定追加挡位）。
- 结果：`tests/simulator/test_robot_server.py` 15 passed；
  全量 `tests/` 1829 passed, 16 skipped（既有跳过，无失败）；
  `uv run ruff check src/ tests/` 通过、`ruff format --check` 349 files already formatted。

## 遗留问题

无。该改动只影响无挡位运动命令（无业务消费者）；后续如需删除
`robot/client.py` 运动方法默认 `SpeedGear.MEDIUM` 参数属另一张票，不在本票范围。
