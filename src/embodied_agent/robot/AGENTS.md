# robot/ — 机械臂模块

一句话定位：AUBO 机械臂的异步 TCP 客户端与高阶抓取/放置服务，位姿数据类与放置位姿合成栈。

## 文件地图

- `client.py` — `RobotClient`：async TCP 客户端（继承 TcpLineClient，LF 分隔 ASCII，client 模式锁内惰性重连；ERROR 响应抛 `RobotCommandError`）；`get_motion_profiles()` 只读解析 Lua 五档四参数（返回 `dict[str, MotionProfileParameters]`，`MotionProfileParameters` 定义于本文件）
- `service.py` — `RobotService`：`move_to`/`goto_waypoint`/`pick_at`/`place_at`/`reset` 等高阶方法；`waypoints` 只读 property 暴露注入的 `WaypointManager`（issue #803，测试/只读场景用，其 get/set 为公开接口）；抓取位姿 rz = 规范角就近对正到当前实测法兰 rz（issue #268；#658 恢复，ADR 0023——#648 锁 rz 已现场证伪推翻），右乘垂直度 ΔR 后按 [Rz(拍照rz)−Rz(抓取rz)]·w 回退杯尖偏心（w 双触测量，置零即纯就近对正）
- `placement/` — 放置位姿合成域子包（issue #932 自顶层 `placement_*` 前缀两文件收编；零转发层，消费方直连文件路径）
  - `composition.py` — `PlacementCorrectionStack` + 纯放置位姿合成：集中垂直度/世界 yaw（学习+板安全）/工具推压/放置高度偏移的施加顺序（ADR 0013：人工六自由度已退出生产热路，栈不再携带该层）；所有 yaw 完成后再按最终工具朝向把 `ToolPushCorrection` 转为世界 XY（issue #328）；栈另携带杯尖水平偏心 `grip_eccentricity_xy`（双触测量 w，issue #658，仅抓取回退消费，`without_compensation` 保留——几何层）
  - `math.py` — 任务域位姿概念：`PickTarget`（视觉→机器人的数据契约，按值传递）、就近对正 `nearest_square_alignment_rad`、杯尖偏心回退 `grip_eccentricity_offset_xy`（issue #658）；自 `pose.py` 改名而来（issue #452）。**协议原语（`RobotPose`、四元数/RPY 数学、速度挡位）已迁入中立底座 `robot_protocol`（ADR 0017）**：`RobotPose.to_dict`/`from_dict`（`float()` 包装 + 标定内容指纹契约，issue #399）、`quaternion_to_rpy`/`rpy_to_quaternion`/`normalize_quaternion`/`quaternion_angle_deg`/`quaternion_multiply`/`quaternion_inverse`/`rotate_vector`、`SpeedGear`/`normalize_speed_gear`/`PickPlaceSpeeds` 的唯一实现地在 `robot_protocol.pose`/`robot_protocol.speed`，本模块不重复定义。**任务二方块/框角数学 `wrap_yaw_deviation_deg`（mod-90 折叠，含 ±45°/0° 浮点吸附）与 `mean_frame_angle_deg`（4θ 圆平均，`min_resultant` 守卫可关，issue #386）已下沉 `robot_protocol.placement_math`（issue #679：calibration 侧 5 处消费构成同层交叉）；框角规范角 `canonical_angle_from_corners` 亦随之下沉（issue #717：相机能力独立成 `embodied_agent/camera` 模块，其数学内核禁止领域层 import）**，全仓消费方直连底座，本模块零框角数学实现（转发层已按 ADR 0017「不留 re-export」前例删除）
- `motion_hub.py` — `MotionControlHub` 统一运动控制互斥器（issue #667 期 4，4c 终态）：模块激活注册表（同一时刻仅一个模块 ID 激活，`activate`/`deactivate`/`active`/`require` + 模块词表 `MOTION_MODULE_IDS` + `MotionBusyError(active_id)` 独立异常）；僵持/断线自动释放——会话模块判活走 `register_liveness(module, probe)`（组合根注册服务 `is_active`/会话视图 active），debug 模块走心跳租约 `heartbeat()`（持有页轮询 `GET /motion/active?holder=debug` 续租、带身份防跨页续命），`reconcile()` 在 activate 冲突路径/require 入口惰性校正（无后台任务），会话启动窗口由 `stale_grace_seconds` 宽限覆盖。原 `operation_gate.py` 租约已随 4c 删除（gate 类、兼容面 acquire/release/busy_for 全仓零残留）
- `waypoint.py` — 机器人点位管理（持久化到 runtime_config/waypoints.json，路径由 AppConfig.waypoint_file 决定；issue #550 起内设点位行永远在、不可删，坐标可经 `clear` 清除回到未示教占位重新示教，`is_builtin` 判定模板内设点位，用户自建点位仍可直接删除）。**生产航点名单一事实来源（issue #578 收 SCENE_OBS 等 4 个、issue #618 补 home/spare_*）**：`SCENE_OBS`/`TASK_CARD_OBS`/`SOURCE_AREA_OBS`/`TARGET_AREA_OBS`/`HOME`/`SPARE_1..4` 常量的唯一实现地已整组下沉 `robot_protocol.waypoint_names`（issue #679：SOURCE/TARGET 两常量因 calibration 侧 4 处消费构成同层交叉下沉，同组其余随迁保整组不分裂），全仓消费方直连底座 import 引用（转发层已删），`DEFAULT_WAYPOINTS` 键引用本模块内部消费的常量，不得再出现独立字面量。`WAYPOINTS_CONFIG_ITEM` 现场配置项描述符（#813：waypoints.json 创建/校验知识归属本模块，组合根 `cli.runtime_config_items()` 装配）。
- `lua/` — AUBO 端 TCP 服务端 Lua 脚本（`robot_tcp_server.aubo` 等，运行在臂侧）

## 关键约定

- **调用方只面向 RobotService 高阶方法**：任务对象/motion flow 不直接拼 wire 命令；位姿合成统一经 `placement/composition.py`，施加顺序不得在调用方私改。
- **运动命令并发**：跨模块的运动下发互斥由 `motion_hub.py` 模块激活注册表保证（issue #667 期 4 终态，原 `operation_gate.py` 租约已删），不要在服务内部加第二把锁；会话服务持 hub 期间判活经 liveness 回调，不得引入超时式自行释放。
- **坐标系与角度**：遵循 `docs/design/coordinate-system.md`；位姿运算使用 `robot_protocol.pose` 的 `RobotPose` 与数学原语，不手搓欧拉角。
- **链路角色**：AUBO 臂 = TCP 服务端，PC = 客户端（PC 主动连出），LF 分隔 ASCII；端口默认 8888（`RobotClient.__init__` 构造默认，可覆盖）

## 插拔验收（issue #816）

- **§8 五锚点（2026-08-24 通过）**：①契约+登记——消费方（agent ctx、calibration 三会话、debug/arm_routes、gui/api）全部经构造注入拿 RobotService，组合根唯一实例化于 cli.py；无消费方自选实现；RobotService 无真实多实现需求（AUBO 单实现），§2.1 不强制 Protocol；②多步流程——`pick_at`/`place_at` 保持服务对象高阶方法（见裁决点①）；③反向依赖——只向下（config / logging_utils / net / runtime_config / robot_protocol / 包内），零上层 import；calibration→robot 的 `motion_hub` 3 处引用是规范 §6 明示的目标形态（能力归属方实现、他方经接口消费）；④测试接口断言——test_robot_service.py / test_robot_client.py / test_waypoint.py 无生产对象私有断言；⑤算法开关——无命中 §5 三条判据的未开关化算法。
- **抓放序列形态（裁决点①：保持服务对象方法，防重复提议）**：`pick_at`/`place_at` 的 movel→descend→grip/release→settle→ascend 是**原子业务操作**（§3.3「单步就能完成的操作直接调服务对象，不强行套序列」）——settle 时序（真空建立/残压泄放的物理等待）与撞机防护（hover 高于物块、issue #125）注释及降序高度逻辑高度局地，抽成动作序列只是搬复杂度、时序与注释 locality 反而变差。备选排除论证：test_robot_service.py 已用公开 client mock 锁命令顺序与位姿合成，语义完整，序列化不带来可删步/可回退价值。
- **校正栈 provider 后注入接缝（裁决点②：保留）**：`set_placement_correction_stack_provider`（service.py 默认单位栈 + 组合根 cli.py:590 一次性绑定）是为破除「robot↔放置校正服务」构造环的后注入接缝——校正服务构建需要 robot，robot 又要在放置热路径现取校正栈；且 provider 是事件循环内的同步调用，不能每次现读盘（阻塞 I/O），故由组合根维护内存快照（cli.py:568-588 `_cup_eccentricity_holder` + 订阅刷新）后整体注入。改快照拉取需动 cli 接线与校正服务发布链，收益不明显。
- **RobotService 职责宽度（裁决点③：不拆）**：连接管理 + 点位 + 抓放 + 位姿合成四类职责是深模块——高阶方法围绕同一「机械臂」领域聚合，拆开只是把复杂度搬去消费方组装。
- **#776 apply_config minor 归属**：`RobotClient.apply_config`（client.py:214-224）直写基类 TcpLineClient 私有 `_host/_port` 并直调 `_close()`（VmClient 同款）——修复落点在 net 基类「重配置」钩子，已登记 #776（open），本票验收仅核对归属、不修。
