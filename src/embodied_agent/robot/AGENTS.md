# robot/ — 机械臂模块

一句话定位：AUBO 机械臂的异步 TCP 客户端与高阶抓取/放置服务，位姿数据类与放置位姿合成栈。

## 文件地图

- `client.py` — `RobotClient`：async TCP 客户端（继承 TcpLineClient，LF 分隔 ASCII，锁内惰性重连；`establish` 连接失败返回 False 不抛，ERROR 响应抛 `RobotCommandError`）；探活命令 GETPOSE；`release()` 连发两次 RELEASE 兜底（issue #207）；`get_motion_profiles()` 只读解析 Lua 五档四参数（返回 `dict[str, MotionProfileParameters]`，该类定义于本文件）
- `service.py` — `RobotService`：`move_to`/`goto_waypoint`/`pick_at`/`place_at`/`place_oriented_at`（叠放定向放置，工包 E #1814：与 place_at 共用 `_place_sequence` 三段单点、无 tray_key）/`reset`（旧公开语义保留）与 `reset_checked`（严格复位，工包 F #1815：连接在场 + HOME 已示教 + RELEASE 回执 + 回 HOME 返回 + 最终 GETPOSE 容差确认全过才 `ResetReceipt.commands_completed=True`，回执只是命令完成证明不冒充真空释放测量；ERROR 停留闩的唯一解除依据）等高阶方法；运动目标 Z 软限幅预检（越界抛 ValueError，XY 不设限，issue #120）；**`goto_waypoint` 未示教守卫（issue #1027）**：点位未示教（全零占位，含 HOME 模板占位）抛 ValueError「点位 X 未示教」，不把占位坐标直发机械臂（复位/收尾/手动 goto 共用此入口，单点防护全覆盖）；`waypoints` 只读 property 暴露注入的 `WaypointManager`（issue #803，其 get/set 为公开接口）；抓取位姿 rz = 规范角就近对正到当前实测法兰 rz（issue #268/#658，ADR 0023），右乘垂直度 ΔR 后按 [Rz(拍照rz)−Rz(抓取rz)]·w 回退杯尖偏心（w 双触测量，置零即纯就近对正）
- `placement/` — 放置位姿合成域子包（零转发层，消费方直连文件路径）
  - `composition.py` — `PlacementCorrectionStack` + 纯放置位姿合成 `compose_place_pose`/`compose_raw_place_pose`/`compose_oriented_place_pose`（叠放定向：wrap90 角差绕世界 Z 一次施加、实测抓取姿态整块沿用不二次施加垂直度、杯尖偏心按目标曝光参考回退一次、仅保留几何高度偏移，工包 E #1814）：放置 rz = 槽实测角对拍照位姿 rz 就近对正（ADR 0029/#1892，推翻 ADR 0022/0023 放置侧锁 rz——板 yaw 通道随之从合成退役，板 yaw 事实留补偿经验供守卫/传播）；施加顺序 = 垂直度（局部右乘）→ 世界 yaw（学习，世界系左乘）→ 工具推压 → 放置高度偏移（ADR 0013：人工六自由度已退出生产热路，栈不携带该层）；所有 yaw 完成后再按最终工具朝向把 `ToolPushCorrection` 转为世界 XY（issue #328）；栈另携带杯尖水平偏心 `grip_eccentricity_xy`（双触测量 w，issue #658，仅抓取回退消费，`without_compensation` 保留——几何层）
  - `math.py` — 任务域位姿概念：`PickTarget`（视觉→机器人的数据契约，按值传递）、`CarriedOrientation`（持块姿态记录：抓取前精拍角 + pick 后实测 GETPOSE，工包 E #1814）、就近对正 `nearest_square_alignment_rad`（issue #268）、杯尖偏心回退 `grip_eccentricity_offset_xy`（issue #658）。**协议原语唯一实现地在 `robot_protocol`（ADR 0017），本模块零重复定义**：`RobotPose` 与四元数/RPY 数学原语、`SpeedGear`/`normalize_speed_gear`/`PickPlaceSpeeds` 在 `robot_protocol.pose`/`robot_protocol.speed`；`wrap_yaw_deviation_deg`/`mean_frame_angle_deg`（4θ 圆平均，`min_resultant` 守卫可关，issue #386）/`canonical_angle_from_corners` 在 `robot_protocol.placement_math`，全仓消费方直连底座
- `motion_hub.py` — `MotionControlHub` 统一运动控制互斥器（issue #667）：模块激活注册表，同一时刻仅一个模块 ID 激活（`activate`/`deactivate`/`active`/`require`；模块词表 `MOTION_MODULE_IDS`、jog 就绪词表 `MOTION_JOG_READY_MODULES`——compensation 不在表内，会话运动为全自动编排；issue #735：homography 出 JOG_READY（会话内 jog 随 tip 步拆出到 tool 会话）、tool 进（杯尖双触贴合修正，仅平移）；冲突抛 `MotionBusyError(active_id)`）；僵持/断线自动释放——会话模块判活走 `register_liveness(module, probe)`（组合根注册服务 `is_active`），debug 模块走心跳租约 `heartbeat()`（持有页轮询 `GET /motion/active?holder=debug` 续租，带身份防跨页续命）；`reconcile()` 在 activate 冲突路径/require 入口惰性校正（无后台任务），会话启动窗口由 `stale_grace_seconds` 宽限覆盖；闩锁（工包 F #1815）`latch`/`unlatch`——ERROR 停留期间模块占用不可被 force 接管、不判死自动释放、deactivate 无效，仅显式复位成功解除
- `waypoint.py` — `WaypointManager` 点位管理：持久化到 runtime_config/waypoints.json（路径由 `AppConfig.waypoint_file` 决定）；**落盘一律走 `atomic_io.write_json`（issue #1030，断电位不留半截文件）**；内设点位行永远在、不可删（`is_builtin` 判定），坐标可经 `clear` 清除回未示教占位重新示教，用户自建点位直接删除；`pose_is_taught` + `TAUGHT_QUAT_NORM_MIN` 未示教占位判定为全仓单一实现；**占位协议无例外**：`DEFAULT_WAYPOINTS` 全部为全零占位（含 HOME，issue #1027——原模板 `y=-0.2,z=0.15,qw=1.0` 违反协议致 `pose_is_taught` 恒真，已归零统一，HOME 必须现场示教才可复位）；**生产航点名单一事实来源**：`SCENE_OBS`/`TASK_CARD_OBS`/`SOURCE_AREA_OBS`/`TARGET_AREA_OBS`/`HOME`/`SPARE_1..4` 常量唯一实现地在 `robot_protocol.waypoint_names`，`DEFAULT_WAYPOINTS` 键引用常量（另含模板内字面量键 `safe_position`），消费方直连底座 import、不转发；`WAYPOINTS_CONFIG_ITEM` 现场配置项描述符（waypoints.json 创建/校验归属本模块，组合根 `cli.runtime_config_items()` 装配）
- `lua/` — AUBO 臂侧 TCP 服务端 Lua 脚本：`robot_tcp_server.aubo`（单路吸盘 T_DI/O_01）/ `robot_tcp_server_no_suction.aubo`（吸盘/光源 IO 全部模拟，只回 OK 不碰硬件）/ `robot_tcp_server_hold.aubo`（双路吸盘：主路 T_DI/O_01 + 真空保持阀 T_DI/O_00，保持阀低电平保持吸气、高电平释放，GRIP/RELEASE 同时驱动两路）

## 关键约定

- **调用方只面向 RobotService 高阶方法**：任务对象/motion flow 不直接拼 wire 命令；位姿合成统一经 `placement/composition.py`，施加顺序不得在调用方私改。
- **运动命令并发**：跨模块运动下发互斥由 `motion_hub.py` 保证，不在服务内部加第二把锁；会话服务持 hub 期间判活经 liveness 回调，不引入超时式自行释放。
- **坐标系与角度**：遵循 `docs/design/coordinate-system.md`；位姿运算使用 `robot_protocol.pose` 的 `RobotPose` 与数学原语，不手搓欧拉角。
- **链路角色**：AUBO 臂 = TCP 服务端，PC = 客户端（PC 主动连出），LF 分隔 ASCII；端口默认 8888（`RobotClient.__init__` 构造默认，可覆盖）。

## 插拔验收（issue #816）

- **§8 五锚点（2026-08-24 通过）**：①契约+登记——消费方（agent ctx、calibration 三会话、debug/arm_routes、gui/api）全部经构造注入拿 RobotService，组合根唯一实例化于 cli.py；AUBO 单实现无多实现需求，§2.1 不强制 Protocol；②多步流程——`pick_at`/`place_at` 保持服务对象高阶方法（见裁决点①）；③反向依赖——只向下（config / logging_utils / net / runtime_config / robot_protocol / 包内），零上层 import；calibration→robot 的 `motion_hub` 3 处引用是规范 §6 明示的目标形态（能力归属方实现、他方经接口消费）；④测试接口断言——test_robot_service.py / test_robot_client.py / test_waypoint.py 无生产对象私有断言；⑤算法开关——无命中 §5 三条判据的未开关化算法。
- **抓放序列形态（裁决点①：保持服务对象方法，防重复提议）**：`pick_at`/`place_at` 的 movel→descend→grip/release→settle→ascend 是原子业务操作——settle 时序（真空建立/残压泄放的物理等待）与撞机防护（hover 高于物块，issue #125）高度局地，抽成动作序列只是搬复杂度；test_robot_service.py 已用公开 client mock 锁命令顺序与位姿合成。
- **校正栈 provider 后注入接缝（裁决点②：保留）**：`set_placement_correction_stack_provider`（service.py 默认单位栈 + 组合根 cli.py `_placement_correction_stack` 一次性绑定）是破除「robot↔标定服务」构造环的后注入接缝——provider 是事件循环内同步调用，不能每次现读盘，由组合根维护内存快照（`_cup_eccentricity_holder` + 订阅刷新）后整体注入。
- **RobotService 职责宽度（裁决点③：不拆）**：连接管理 + 点位 + 抓放 + 位姿合成围绕同一「机械臂」领域聚合，拆开只是把复杂度搬去消费方组装。
- **#776 apply_config 归属**：`RobotClient.apply_config` 直写基类 TcpLineClient 私有 `_host/_port` 并直调 `_close()`（VmClient 同款）——修复落点在 net 基类「重配置」钩子，已登记 #776，本模块不改。
