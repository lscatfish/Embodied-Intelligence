# robot/ — 机械臂模块

一句话定位：AUBO 机械臂的异步 TCP 客户端与高阶抓取/放置服务，位姿数据类与放置位姿合成栈。

## 文件地图

- `client.py` — `RobotClient`：async TCP 客户端（继承 TcpLineClient，LF 分隔 ASCII，client 模式锁内惰性重连；ERROR 响应抛 `RobotCommandError`）
- `service.py` — `RobotService`：`move_to`/`goto_waypoint`/`pick_at`/`place_at`/`reset` 等高阶方法；抓取位姿在垂直度 ΔR 右乘后按 tool_tip 回退杯尖 XY，使杯尖精确落在视觉目标上（issue #291）
- `placement_composition.py` — `PlacementCorrectionStack` + 纯放置位姿合成：集中垂直度/世界 yaw（学习+板安全）/工具推压/放置高度偏移的施加顺序（ADR 0013：人工六自由度已退出生产热路，栈不再携带该层）；所有 yaw 完成后再按最终工具朝向把 `ToolPushCorrection` 转为世界 XY（issue #328）；`tool_tip` 字段供抓取 `compute_pick_target` 做杯尖位置补偿（issue #291）
- `pose.py` — `RobotPose` / `PickTarget` 数据类；位姿持久化拆装单点（issue #399）：`RobotPose.to_dict`/`from_dict`（`x,y,z,qw,qx,qy,qz` 全 `float()` 包装——float 包装是格式的一部分，标定层指纹对其 repr 取 SHA-256）与 `quaternion_to_rpy`（元组四元数 → RPY，与 `rx/ry/rz` 属性同源）是全库唯一实现地；位姿数学层（issue #385）：`normalize_quaternion`（归一化 + qw≥0 符号规范）、`quaternion_angle_deg`（夹角，对 q/-q 不敏感）、`quaternion_multiply` / `quaternion_inverse` / `rotate_vector` 为全库四元数与向量旋转唯一实现；`nearest_square_alignment_rad`（正方形 90° 对称就近对正，行进旋转恒 ≤45°，issue #268）；`wrap_yaw_deviation_deg`（mod-90 折叠到 `[-45°, 45°)`，含 ±45°/0° 浮点吸附）与 `mean_frame_angle_deg`（4θ 圆平均，`min_resultant` 守卫可关）为全库角度折叠/圆平均唯一实现（issue #386）
- `operation_gate.py` — 机械臂全局操作租约，防止不同业务流程并发下发运动命令
- `speed.py` — AUBO 运动速度挡位
- `waypoint.py` — 机器人点位管理（持久化到 data/waypoints.json）
- `lua/` — AUBO 端 TCP 服务端 Lua 脚本（`robot_tcp_server.aubo` 等，运行在臂侧）

## 关键约定

- **调用方只面向 RobotService 高阶方法**：任务对象/motion flow 不直接拼 wire 命令；位姿合成统一经 `placement_composition.py`，施加顺序不得在调用方私改。
- **运动命令并发**：跨流程的运动下发互斥由 `operation_gate.py` 租约保证，不要在服务内部加第二把锁。
- **坐标系与角度**：遵循 `docs/design/coordinate-system.md`；位姿运算使用 `pose.py` 数据类方法，不手搓欧拉角。
