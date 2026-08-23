# robot/ — 机械臂模块

一句话定位：AUBO 机械臂的异步 TCP 客户端与高阶抓取/放置服务，位姿数据类与放置位姿合成栈。

## 文件地图

- `client.py` — `RobotClient`：async TCP 客户端（继承 TcpLineClient，LF 分隔 ASCII，client 模式锁内惰性重连；ERROR 响应抛 `RobotCommandError`）；`get_motion_profiles()` 只读解析 Lua 五档四参数（返回 `dict[str, MotionProfileParameters]`，`MotionProfileParameters` 定义于本文件）
- `service.py` — `RobotService`：`move_to`/`goto_waypoint`/`pick_at`/`place_at`/`reset` 等高阶方法；`waypoints` 只读 property 暴露注入的 `WaypointManager`（issue #803，测试/只读场景用，其 get/set 为公开接口）；抓取位姿 rz = 规范角就近对正到当前实测法兰 rz（issue #268；#658 恢复，ADR 0023——#648 锁 rz 已现场证伪推翻），右乘垂直度 ΔR 后按 [Rz(拍照rz)−Rz(抓取rz)]·w 回退杯尖偏心（w 双触测量，置零即纯就近对正）
- `placement_composition.py` — `PlacementCorrectionStack` + 纯放置位姿合成：集中垂直度/世界 yaw（学习+板安全）/工具推压/放置高度偏移的施加顺序（ADR 0013：人工六自由度已退出生产热路，栈不再携带该层）；所有 yaw 完成后再按最终工具朝向把 `ToolPushCorrection` 转为世界 XY（issue #328）；栈另携带杯尖水平偏心 `grip_eccentricity_xy`（双触测量 w，issue #658，仅抓取回退消费，`without_compensation` 保留——几何层）
- `placement_math.py` — 任务域位姿概念：`PickTarget`（视觉→机器人的数据契约，按值传递）、就近对正 `nearest_square_alignment_rad`、杯尖偏心回退 `grip_eccentricity_offset_xy`（issue #658）；自 `pose.py` 改名而来（issue #452）。**协议原语（`RobotPose`、四元数/RPY 数学、速度挡位）已迁入中立底座 `robot_protocol`（ADR 0017）**：`RobotPose.to_dict`/`from_dict`（`float()` 包装 + 标定内容指纹契约，issue #399）、`quaternion_to_rpy`/`rpy_to_quaternion`/`normalize_quaternion`/`quaternion_angle_deg`/`quaternion_multiply`/`quaternion_inverse`/`rotate_vector`、`SpeedGear`/`normalize_speed_gear`/`PickPlaceSpeeds` 的唯一实现地在 `robot_protocol.pose`/`robot_protocol.speed`，本模块不重复定义。**任务二方块/框角数学 `wrap_yaw_deviation_deg`（mod-90 折叠，含 ±45°/0° 浮点吸附）与 `mean_frame_angle_deg`（4θ 圆平均，`min_resultant` 守卫可关，issue #386）已下沉 `robot_protocol.placement_math`（issue #679：calibration 侧 5 处消费构成同层交叉）；框角规范角 `canonical_angle_from_corners` 亦随之下沉（issue #717：相机能力独立成 `embodied_agent/camera` 模块，其数学内核禁止领域层 import）**，全仓消费方直连底座，本模块零框角数学实现（转发层已按 ADR 0017「不留 re-export」前例删除）
- `motion_hub.py` — `MotionControlHub` 统一运动控制互斥器（issue #667 期 4，4c 终态）：模块激活注册表（同一时刻仅一个模块 ID 激活，`activate`/`deactivate`/`active`/`require` + 模块词表 `MOTION_MODULE_IDS` + `MotionBusyError(active_id)` 独立异常）；僵持/断线自动释放——会话模块判活走 `register_liveness(module, probe)`（组合根注册服务 `is_active`/会话视图 active），debug 模块走心跳租约 `heartbeat()`（持有页轮询 `GET /motion/active?holder=debug` 续租、带身份防跨页续命），`reconcile()` 在 activate 冲突路径/require 入口惰性校正（无后台任务），会话启动窗口由 `stale_grace_seconds` 宽限覆盖。原 `operation_gate.py` 租约已随 4c 删除（gate 类、兼容面 acquire/release/busy_for 全仓零残留）
- `waypoint.py` — 机器人点位管理（持久化到 runtime_config/waypoints.json，路径由 AppConfig.waypoint_file 决定；issue #550 起内设点位行永远在、不可删，坐标可经 `clear` 清除回到未示教占位重新示教，`is_builtin` 判定模板内设点位，用户自建点位仍可直接删除）。**生产航点名单一事实来源（issue #578 收 SCENE_OBS 等 4 个、issue #618 补 home/spare_*）**：`SCENE_OBS`/`TASK_CARD_OBS`/`SOURCE_AREA_OBS`/`TARGET_AREA_OBS`/`HOME`/`SPARE_1..4` 常量的唯一实现地已整组下沉 `robot_protocol.waypoint_names`（issue #679：SOURCE/TARGET 两常量因 calibration 侧 4 处消费构成同层交叉下沉，同组其余随迁保整组不分裂），全仓消费方直连底座 import 引用（转发层已删），`DEFAULT_WAYPOINTS` 键引用本模块内部消费的常量，不得再出现独立字面量。`WAYPOINTS_CONFIG_ITEM` 现场配置项描述符（#813：waypoints.json 创建/校验知识归属本模块，组合根 `cli.runtime_config_items()` 装配）。
- `lua/` — AUBO 端 TCP 服务端 Lua 脚本（`robot_tcp_server.aubo` 等，运行在臂侧）

## 关键约定

- **调用方只面向 RobotService 高阶方法**：任务对象/motion flow 不直接拼 wire 命令；位姿合成统一经 `placement_composition.py`，施加顺序不得在调用方私改。
- **运动命令并发**：跨模块的运动下发互斥由 `motion_hub.py` 模块激活注册表保证（issue #667 期 4 终态，原 `operation_gate.py` 租约已删），不要在服务内部加第二把锁；会话服务持 hub 期间判活经 liveness 回调，不得引入超时式自行释放。
- **坐标系与角度**：遵循 `docs/design/coordinate-system.md`；位姿运算使用 `robot_protocol.pose` 的 `RobotPose` 与数学原语，不手搓欧拉角。
