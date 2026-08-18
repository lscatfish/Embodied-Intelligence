# 2026-08-18 抽取运动执行器（issue #481）：simulator/motion_executor.py，TCP 服务端切 adapter

## 修改文件清单

- `src/simulator/motion_executor.py`（新增）
- `src/simulator/robot_server.py`（重写为薄 adapter）
- `src/simulator/runner.py`（显式构造 MotionExecutor 注入 robot_server）
- `src/simulator/__init__.py`（导出 MotionExecutor/MotionOutcome）
- `tests_simulator/test_motion_executor.py`（新增直测）
- `src/simulator/AGENTS.md`（文件地图 + 语义段落同步）

## 功能点

把锁在 `robot_server.py` TCP 连接处理内部的机械臂运动语义抽成独立 deep module
`motion_executor.py`（issue #481，sub(#480)），为 #457（Web 面板机械臂按钮）提供可复用
命令通道。纯内部重构，通信协议零改动（ADR 0019 红线）。

1. **新模块 `motion_executor.py`** 容纳全部运动语义：
   - 五档运动档案表 `MOTION_PROFILES` 与时长模型（线距离/末端速度 与 姿态变化/关节
     速度 取大者；`time_scale` 只压缩墙钟）；`DEFAULT_STEP_HZ` 为插值步进频率。
   - 插值步进：位置线性 + 四元数 slerp（`_slerp`/`_quaternion_angle`/`normalize_quaternion`
     随迁，模块内最小实现）。
   - 碰撞钳制回退：每步 `move_flange` 后调 `world.check_motion_collision`，碰撞回退到
     碰撞前最后无穿透位姿并以 `MotionOutcome(status="clamped")` 返回，超限信息随
     `collision.over_limit` 透出。
   - STOP 事件与运动串行锁（从 server 迁入）；`time_scale`/`step_hz` 成为构造参数。
   - 工作半径预检留在 `move_to` 内（越界 → out_of_radius）。
2. **接口**：`async move_to(target: RobotPose, gear: str) -> MotionOutcome`；`MotionOutcome`
   为值对象：`status: completed|stopped|clamped|out_of_radius` + `final_pose` + 碰撞信息
   （可选）；`stop()` 暴露 STOP 语义（运动外幂等，下一次 move_to 开始时清除事件）。
   未知挡位抛 ValueError（执行器自身输入校验；TCP 层在解析时已挡下）。
3. **TCP 服务端切 adapter**：`_handle_command` 解析后调 `executor.move_to`，新增
   `_motion_outcome_to_response` 把 `MotionOutcome` 映射回协议串——completed/clamped →
   `OK`（ADR 0019 决策 5：碰撞钳制永不回错误码）、stopped → `ERROR,STOPPED`、
   out_of_radius → `ERROR,IK_FAIL`。超限日志（穿透/力超 CollisionLimits）保留在 adapter
   内，措辞与迁移前完全一致（logger 仍为 `simulator.robot_server`，既有超限测试零改动
   通过）。GRIP/RELEASE/LIGHT_ON/OFF/GETPOSE/GET_MOTION_PROFILES 不进执行器，留在
   server 层不动。MOVEJ/MOVEL 目标四元数解析仍复用 `normalize_quaternion`（零模 → BAD_ARGS）。
4. **构造注入**：`create_robot_server(world, host, port, time_scale, *, step_hz)` 工厂签名
   不变、内部自建执行器（既有测试零改动）；`SimRobotTcpServer.__init__` 新增可选
   `motion_executor` 参数；`runner.py` 显式构造一个 `MotionExecutor` 注入 robot_server，
   为 #457 面板复用同一实例铺路。
5. **测试**：新增 `tests_simulator/test_motion_executor.py` 直测执行器（time_scale 加速
   时长、STOP 打断、STOP 运动外幂等、碰撞钳制回退、超限 over_limit 透出、工作半径拒绝、
   挡位/构造参数校验）；`test_robot_server.py` TCP 测试一行不动，作为协议不变的兜底。

## 测试结果

- `uv run pytest tests_simulator/ -v` → **128 passed**（含新增直测 9 个 + 既有
  `test_robot_server.py` 15 个协议兜底全绿，其中超限日志测试 `test_collision_over_limit_logged`
  未改动即通过，证明协议/日志措辞零变化）。
- `uv run ruff check src/ tests_simulator/` → All checks passed。
- `uv run ruff format --check`（改动文件）→ 已格式化。

## 遗留问题 / 下一步

1. 术语「运动执行器」本票在 `src/simulator/AGENTS.md` 落档；`CONTEXT.md` 未检索到该词条
   （issue 描述称已入库，实际当前分支未含），如需入库请在领域文档流程中补。
2. #457 面板机械臂按钮：复用本执行器实例（runner 已注入），新增 REST 端点与按钮 UI 属
   该票范围，本票不做。
