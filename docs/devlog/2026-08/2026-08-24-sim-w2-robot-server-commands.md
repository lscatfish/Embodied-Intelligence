# 2026-08-24 仿真 robot_server 命令分发表收敛（issue #870，sim 侧）

## 背景

issue #870（母 issue #867 sim W2）：把 `net/robot_server.py` 的 `_handle_command`
10 分支 if 链收敛为命令注册表——新命令接入 = 一条表项而非 if 分支，`_parse_motion`
内部的命令 if 链同步收敛。**协议串一字不改**（OK/ERROR 映射、BAD_ARGS/
BAD_SPEED_GEAR/UNKNOWN_CMD 语义、`ERROR,EMPTY` 空命令路径逐字节保留），
`test_robot_server.py` 全绿为回归基准（协议级字节测试）。

## 修改文件

- `src/simulator/net/robot_server.py`：命令注册表改造（本次核心）
- `src/simulator/AGENTS.md`：net/robot_server 条目（第 27 行）增量追加命令注册表一句描述
- 新建 `docs/devlog/2026-08/2026-08-24-sim-w2-robot-server-commands.md`（本文件）

## 变更要点

1. **运动命令注册表 `_MOTION_SPECS`**：`@dataclass(frozen=True) _MotionSpec`
   （`arg_count` 协议数值参数个数 + `parse` 纯函数 `(list[str], RobotPose) -> RobotPose`）；
   MOVEJ=7 / MOVEL=7 / MOVE_REL=3 / ROTATE_REL=3 / DESCEND=1 / ASCEND=1。
   `_parse_motion` 六分支拆为纯函数：`_parse_absolute`（MOVEJ/MOVEL，绝对位姿 +
   四元数归一化校验）/ `_parse_relative` / `_parse_rotate`（RPY Z-Y-X 序叠加，
   同 coordinate-system.md §1）/ `_parse_descend` / `_parse_ascend`；`current`
   由调用方传入，数值转 float 收敛到 `_parse_floats`（解析失败统一 BAD_ARGS）。
2. **非运动命令分发表 `_SIMPLE_HANDLERS`**：GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/
   GETPOSE/GET_MOTION_PROFILES/STOP，handler 统一签名
   `Callable[[SimRobotTcpServer, list[str]], str]`；GETPOSE（`POSE,` +
   `flange.to_command_args()`）、GET_MOTION_PROFILES（MOTION_PROFILES 展开）逻辑
   原样搬入对应 handler；原实例方法 `_grip`/`_release` 收编为模块级 handler
   （`_notify_light_change` 保留实例方法供 LIGHT 两 handler 复用）。
3. **`_handle_command` 收窄**：取命令名 → 查 `_MOTION_SPECS`（`_parse_motion(spec,
   ...)` + `move_to` + `_motion_outcome_to_response`）或 `_SIMPLE_HANDLERS`
   （直接分发）→ 两表皆无 → 现 `ERROR,UNKNOWN_CMD,<cmd>` 路径；**异常映射三件套
   原样保留在同一外层 try/except**（顺序不变：`_CommandError` → `ERROR,<exc>` 先于
   `WorkRadiusExceededError` → `ERROR,IK_FAIL` 先于 `SpringOverCompressionError`
   → `ERROR,SPRING_OVERTRAVEL`）。
4. **挡位语义不变**：`_parse_motion` 统一校验参数个数（`spec.arg_count + 1`，无挡位
   BAD_ARGS）与挡位合法性（`normalize_speed_gear` 失败 BAD_SPEED_GEAR，issue #587）。

## 行为不变红线核查

- 协议输出串逐字节不变（含 `ERROR,<cmd>` 回显、`ERROR,EMPTY` 空命令路径）；超限
  碰撞仍只写 sim 内部日志，不进任何协议响应
- 错误映射顺序与优先级不变（`_CommandError` 先于 WorkRadiusExceededError 先于
  SpringOverCompressionError，现 except 顺序原样）
- 并发模型不变（执行器串行锁 + STOP 事件在 MotionExecutor，本层不引入新锁）
- docstring 命令清单（MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND/GRIP/
  RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES + STOP）不随实现变化

## 自查项

- `grep -n "if cmd ==" src/simulator/net/robot_server.py` == 0（`_handle_command`
  与 `_parse_motion` 的命令 if 链全部消失，命中计数为 0）

## 测试结果

- `uv run pytest tests/simulator/test_robot_server.py -v`：全绿（协议级字节回归基准）
- `uv run pytest tests/simulator/ -v`：全绿
- `uv run ruff check src/ tests/`：通过（0 错误）
- `uv run ruff format src/ tests/`：通过（0 文件需格式化，改动已符合格式）
- WebGL 语义测试（render/webgl/）无浏览器自动 skip 属正常

## 遗留问题 / 下一步

- 无。母 issue #867 由主代理回写一行结论并合入 sim。
