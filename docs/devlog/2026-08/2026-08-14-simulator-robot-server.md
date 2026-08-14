# 2026-08-14 仿真机械臂 TCP 服务（issue #405）

## 修改文件

- `src/embodied_agent/simulator/robot_server.py`（新增）— 仿真机械臂 TCP 服务端
- `src/embodied_agent/simulator/__init__.py` — 导出 `SimRobotTcpServer` / `create_robot_server`，更新模块 docstring
- `src/embodied_agent/simulator/AGENTS.md` — 文件地图追加 robot_server.py，定位与工作半径条目同步
- `tests_simulator/test_robot_server.py`（新增）— 真实 RobotClient 直连测试
- `docs/devlog/2026-08/2026-08-14-simulator-robot-server.md`（本文件）

## 新增功能点

- asyncio TCP 服务端（`create_robot_server(world, host, port, time_scale=...)`），与 `robot/client.py` 全协议兼容（LF 分隔一问一答）：MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND/GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES/STOP。
- 运动时长模型：`max(线距离/gear 末端速度, 姿态变化/gear 关节速度)`（五档表数值沿用冒烟服务）；`time_scale`（默认 1.0）只压缩墙钟时长。
- 插值：位置线性 + 四元数 slerp（最短路径；transform/ 与 robot/pose.py 无现成实现，模块内最小实现，约 20Hz 步进写 `SimWorld.move_flange`），到位才回 OK；运动中 GETPOSE 返回当前插值位姿。
- STOP 经共享事件打断在途运动（在途 move 回 `ERROR,STOPPED`，STOP 回 OK）；运动命令由锁串行化，多客户端一问一答。
- 幂等：GRIP 已持有/未吸到回 OK；RELEASE 空吸盘回 OK（兼容 client.release() 双发兜底）。
- 错误映射：越界 → `ERROR,IK_FAIL`（启动前预检、法兰不动，最终校验仍以 SimWorld 为准）；弹簧超限 → `ERROR,SPRING_OVERTRAVEL`；参数 → `ERROR,BAD_ARGS`；挡位 → `ERROR,BAD_SPEED_GEAR`。

## 测试结果

- `uv run pytest tests_simulator/ -v`：30 passed（新增 13 项 robot_server 测试 + 既有 17 项世界模型测试），4.3s。
- `uv run ruff check src/embodied_agent/simulator/ tests_simulator/`：通过（N818 要求异常名带 Error 后缀，`_MotionStoppedError`）。
- `uv run ruff format`：已格式化。
- 测试用真实 RobotClient 不改一行跑通：GETPOSE/各运动命令/抓放全流程（红块落红槽 IN_SLOT）/五档表/错误路径/RELEASE 双发幂等/STOP 中断在途运动。

## 遗留问题

- RobotService.pick_at/place_at 端到端（含点位/配置/transform 接线）留给后续集成 ticket；本 ticket 验证到 client 命令层全兼容。
- MOVEJ/MOVEL 在仿真中不区分关节/直线轨迹（轨迹是仿真量，协议与时长语义一致）。
