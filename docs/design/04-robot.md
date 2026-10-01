# 机械臂模块详细设计

## 概述

AUBO 机械臂运行 Lua 脚本（AUBOScript），与 PC Agent 通过 TCP 通信，采用**命令-响应、LF 分帧**的文本协议。

**核心原则：Lua 只执行原子运动命令，Agent 编排所有逻辑。**

- Lua = 命令执行器（收一条 → 动一下 → 回 OK / ERROR / POSE）
- Agent = 决策者（决定运动顺序、插入视觉检查、错误处理）
- 吸盘由 Agent 通过 `GRIP` / `RELEASE` 命令控制
- 光源协议命令为 `LIGHT_ON` / `LIGHT_OFF`，但仅前端手动触发（调试路由），Agent 不自动开关（issue #794）


## 连接模式

机器人恒为 **TCP 服务端**，PC 作为客户端主动连接（`RobotClient` 继承 `TcpLineClient`）。
`robot_host`/`robot_port` 由 `AppConfig` 配置，热更新时断开当前连接、下条命令锁内惰性重连新地址。

| PC 角色 | 机器人 / Lua 角色 | Lua 脚本 | 手册接口 |
|---------|-----------------|----------|----------|
| TCP 客户端（主动连接机械臂） | TCP 服务端（监听 8888） | `robot_tcp_server.aubo` | 10.2 `tcp.server` |

Lua 脚本调用 `tcp.server.listen(LISTEN_PORT)` 监听，PC 以 `asyncio.open_connection` 主动连接
`robot_host:robot_port`。脚本带断线重等循环，PC 断开后 Lua 继续监听，无需重启。

`RobotClient.establish()` 同步完成首次连接；失败返回 `False` 不抛异常（与 `VmClient.connect`
一致的软失败语义），后续命令在锁内**惰性重连**。

`establish()` 只表示 TCP 建连原语，不作为 `serve` 的业务就绪判据。启动阶段经 `RobotService.probe()` 发送只读 `GETPOSE` 并收到协议响应后才记录“AUBO 已连接”；纯 TCP 握手成功但 Lua 不处理命令时仍判未连接。首次探活失败不阻塞主服务启动，后续业务命令仍可锁内惰性重连。

> 注：早期曾保留 PC 做服务端的备用 `server` 模式（Lua 以 `tcp.client` 反连），因无现役 Lua 脚本
> 且单客户端语义下探活复用业务连接更可靠，已于 2026-07-28 视觉单一接缝重构中移除。


## 与旧脚本的区别

| 旧脚本（aubo_pe） | 新设计 |
|---|---|
| AUBO 主动发 CAPTURE 请求 | PC 主动下发命令 |
| PC 一次给两个坐标，Lua 跑完 7 步 | PC 逐步下发原子命令 |
| Lua 自己编排运动序列 | `RobotService` / Agent 编排，Lua 只执行 |
| 不控制吸盘 | 支持 `GRIP` / `RELEASE` |
| 无法中途插入检查 | 每步之间 Agent 可插入视觉/判断 |
| 同步 TCP 客户端 | asyncio 原生，支持并发安全与取消保护 |


## TCP 协议

### 基本规则

- 报文以 LF（`\n`）结尾，兼容 CRLF
- 纯 ASCII
- 命令-响应模式：PC 发一条 → AUBO 执行 → 回一条
- 最大帧长 512 字节
- 所有命令串行执行：PC 端用 `asyncio.Lock` 保证一问一答

### 命令表（PC → AUBO）

| 命令 | 格式 | 说明 |
|------|------|------|
| 关节运动（绝对） | `MOVEJ,x,y,z,qw,qx,qy,qz[,speed_gear]\n` | 关节插值到目标位姿 |
| 直线运动（绝对） | `MOVEL,x,y,z,qw,qx,qy,qz[,speed_gear]\n` | 直线插值到目标位姿 |
| 相对平移 | `MOVE_REL,dx,dy,dz[,speed_gear]\n` | 相对当前位置平移（米） |
| 相对旋转 | `ROTATE_REL,droll,dpitch,dyaw[,speed_gear]\n` | 相对当前姿态旋转（弧度） |
| 下降 | `DESCEND,distance[,speed_gear]\n` | 从当前位置直线下降 N 米 |
| 上升 | `ASCEND,distance[,speed_gear]\n` | 从当前位置直线上升 N 米 |
| 吸盘吸取 | `GRIP\n` | 开启吸盘（Tool DO `T_DI/O_01`） |
| 吸盘释放 | `RELEASE\n` | 关闭吸盘（PC 侧 `release()` 连发两次、间隔 ~0.3s 各自等 OK：Lua 写 IO 后无回读校验，指令层 OK ≠ 物理已释放，双发防偶发丢失/未生效，幂等无害，issue #207） |
| 查询位姿 | `GETPOSE\n` | 返回当前末端位姿（必有 `POSE,...` 回执） |
| 查询运动档案 | `GET_MOTION_PROFILES\n` | 只读返回 Lua 当前五档四参数，不改变运动或参数 |
| 光源开 | `LIGHT_ON\n` | User DO `U_DO_00` = 1 |
| 光源关 | `LIGHT_OFF\n` | User DO `U_DO_00` = 0 |
| 急停 | `STOP\n` | 立即停止所有运动。PC 不再发送（#75），仅仿真侧扩展命令 |

### 响应表（AUBO → PC）

| 响应 | 格式 | 说明 |
|------|------|------|
| 成功 | `OK\n` | 命令执行完成 |
| 位姿回复 | `POSE,x,y,z,qw,qx,qy,qz\n` | `GETPOSE` 的回复 |
| 运动档案回复 | `MOTION_PROFILES,<name>,<joint_velocity>,<joint_acceleration>,<end_velocity>,<end_acceleration>,...\n` | `GET_MOTION_PROFILES` 的回复；固定五档顺序，共 26 个字段 |
| 错误 | `ERROR,reason\n` | 执行失败（IK 失败、超限、未知命令、参数错误等） |

运动挡位作为最后一个可选字段，不区分大小写；省略时使用 `MEDIUM`。Lua 固定定义每档的四项物理参数：

| 档案 | 关节速度（rad/s） | 关节加速度（rad/s²） | 末端速度（m/s） | 末端加速度（m/s²） |
| --- | ---: | ---: | ---: | ---: |
| `VERY_SLOW` | 0.05 | 0.075 | 0.025 | 0.05 |
| `SLOW` | 0.10 | 0.15 | 0.05 | 0.10 |
| `MEDIUM` | 0.20 | 0.30 | 0.10 | 0.20 |
| `FAST` | 0.40 | 0.60 | 0.20 | 0.40 |
| `VERY_FAST` | 0.80 | 1.20 | 0.40 | 0.80 |

每次运动前，Lua 同时应用所选档案的关节速度、关节加速度、末端速度和末端加速度；`VERY_FAST` 末端速度为 `0.4 m/s`。非法挡位不执行运动并返回 `ERROR,BAD_SPEED_GEAR`。Lua 的 `MOTION_PROFILES` 表是四项物理参数的唯一事实来源；PC 只通过只读协议查询，不维护另一份可编辑参数表。PC 侧已废弃 `SPEED` 命令（`RobotClient.set_speed` 已删除）；Lua 端仍保留协议兼容性，但不再由 Agent 下发。

### 坐标系统

- 位置：米（m），机器人 Base 坐标系
- 姿态：四元数（qw, qx, qy, qz）
- 相对移动：米（m）
- 相对旋转：弧度（rad）
- 速度：米/秒（m/s）


## RobotPose 数据类

```python
@dataclass
class RobotPose:
    """机器人末端位姿（Base 坐标系）。位置单位：米，姿态：四元数。"""

    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    qw: float = 1.0
    qx: float = 0.0
    qy: float = 0.0
    qz: float = 0.0

    def to_command_args(self) -> str:
        """转为命令参数字符串：x,y,z,qw,qx,qy,qz"""
        return f"{self.x},{self.y},{self.z},{self.qw},{self.qx},{self.qy},{self.qz}"

    @property
    def rx(self) -> float: ...   # 从四元数提取 Roll (rad)
    @property
    def ry(self) -> float: ...   # 从四元数提取 Pitch (rad)
    @property
    def rz(self) -> float: ...   # 从四元数提取 Yaw (rad)

    @classmethod
    def from_command_string(cls, s: str) -> RobotPose:
        """从 POSE,x,y,z,qw,qx,qy,qz 字符串解析。"""
```

辅助函数：

```python
def rpy_to_quaternion(roll: float, pitch: float, yaw: float) -> tuple[float, float, float, float]:
    """RPY (rad) → 四元数 (qw, qx, qy, qz)。旋转顺序 Z-Y-X。"""
```


## RobotClient — PC 端控制类

```python
class RobotCommandError(RuntimeError):
    """Lua 返回 ERROR,* 或异常响应（IK 失败/参数错误/未知命令）。"""


@dataclass(frozen=True)
class MotionProfileParameters:
    joint_velocity: float
    joint_acceleration: float
    end_velocity: float
    end_acceleration: float


class RobotClient:
    """AUBO 机械臂 TCP 控制客户端（asyncio 原生）。

    每个方法 = 一个原子命令，发送后等待响应。
    """

    def __init__(self, host: str = "0.0.0.0", port: int = 8888,
                 timeout: float = 30.0, logger=None):
        """初始化。host/port 从 config 读取（机器人恒为服务端，PC 主动连接）。"""

    # ─── 连接管理 ───

    async def establish(self) -> bool:
        """建立连接，返回是否已连接。

        同步完成首次连接；失败返回 False 不抛，后续命令锁内惰性重连。
        """

    async def disconnect(self) -> None:
        """瞬时断开连接，允许后续命令惰性重连。"""

    async def close(self) -> None:
        """终止关闭连接，打断挂起事务并禁止后续重连。"""

    @property
    def is_connected(self) -> bool:
        """AUBO 是否已连接。"""

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数：断开当前连接，下条命令锁内惰性重连新地址。"""

    async def probe(self) -> bool:
        """探活：GETPOSE 真实收发往返（只读查询，无运动副作用）。

        仅查 socket 存在性会被 TCP 半开连接欺骗，因此必须做一次真实命令往返。
        """

    # ─── 绝对运动 ───

    async def movej(self, pose: RobotPose,
                    speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
    async def movel(self, pose: RobotPose,
                    speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...

    # ─── 相对运动 ───

    async def move_rel(self, dx: float, dy: float, dz: float,
                       speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
    async def rotate_rel(self, droll: float, dpitch: float, dyaw: float,
                         speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
    async def descend(self, distance: float,
                      speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
    async def ascend(self, distance: float,
                     speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...

    # ─── I/O / 查询 ───

    async def grip(self) -> bool: ...
    async def release(self) -> bool: ...
    async def light_on(self) -> bool: ...
    async def light_off(self) -> bool: ...
    async def get_pose(self) -> RobotPose:
        """获取当前末端位姿。ERROR 响应抛 RobotCommandError，不静默。"""

    async def get_motion_profiles(self) -> dict[str, MotionProfileParameters]:
        """读取 Lua 固定的五档四参数；异常或不完整响应立即报错。"""
```

`get_motion_profiles()` 严格要求 `MOTION_PROFILES` 前缀、26 个字段以及 `VERY_SLOW → SLOW → MEDIUM → FAST → VERY_FAST` 固定顺序；每项参数必须可解析为大于零的有限浮点数。字段数、档位名/顺序或数值任一不符均抛 `RobotCommandError`，不返回部分结果、不缓存旧值。

### 并发与取消保护

- `asyncio.Lock` 串行化一问一答，保证同一连接上的命令与响应不交错。
- `client` 模式的惰性重连在锁内进行，避免并发命令双重连接。
- `asyncio.shield` 保护底层收发：调用方协程被取消时，当前事务仍会完成，确保 socket 流不错位，Lua 的响应总能被正确消费。
- `RobotClient` 与 `VmClient` 共用 `TcpLineClient` 的失败冷却：不仅建连失败，建连成功后的超时、EOF、reset 等事务失败也会打开冷却；排队/新增请求在冷却期内快速失败，避免离线时逐个重连并累积完整通信超时。冷却过期后的首次真连为半开探测（HALF_OPEN）：单飞保证任意时刻最多一次真连，成功清冷却转 READY，失败重回 COOLDOWN。
- 每条命令有统一 deadline，覆盖排队等锁、锁内建连、写入、读取完整链路：锁被长事务占用时排队命令按自身超时快速失败（排队超时不计入通信失败、不打开冷却）。连接状态经 `state` 只读暴露（disconnected/connecting/ready/cooldown/half_open/closing）。
- TCP 层不自动重试 `MOVEJ`、`MOVEL`、`GRIP`、`RELEASE` 等命令。通信失败时命令是否已在 Lua 执行无法确定，自动重放可能导致重复运动或 I/O 操作，必须由掌握业务上下文的上层显式裁决。
- `disconnect()` 保留允许后续惰性重连的语义；进程退出调用 `RobotService.close()` → `RobotClient.close()`，终止型关闭会主动打断挂起事务并阻止锁外排队请求重新建连。
- Lua 返回 `ERROR,*` 时，所有命令方法（含 `get_pose`）抛 `RobotCommandError`，禁止带病继续抓放序列。

这些约束只改变 PC 侧连接生命周期与失败调度，AUBO 的 LF 分帧、8888 端口、命令名、参数和响应字段完全不变。


## RobotService — 高阶动作封装

```python
class RobotService:
    """机械臂服务。任务对象只调这里的方法，不关心原子命令细节。"""

    def __init__(self, client: RobotClient, waypoints: WaypointManager,
                 config: AppConfig, logger=None):
        ...

    @property
    def is_connected(self) -> bool: ...

    async def apply_config(self, *, host: str, port: int) -> bool: ...
    async def probe(self) -> bool: ...

    # 精确坐标运动
    async def move_to(self, pose: RobotPose, speed_gear: SpeedGear | str | None = None) -> bool: ...
    async def move_line_to(self, pose: RobotPose, speed_gear: SpeedGear | str | None = None) -> bool: ...
    async def move_rel(self, dx: float, dy: float, dz: float,
                       speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
    async def rotate_rel(self, droll: float, dpitch: float, dyaw: float,
                         speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
    async def get_pose(self, *, logged: bool = True) -> RobotPose: ...

    # 点位运动
    @property
    def calibration_gear(self) -> str: ...

    async def goto_waypoint(self, name: str, speed_gear: SpeedGear | str | None = None) -> bool:
        """按命名点位查表后 move_to。点位不存在抛 KeyError；点位未示教（全零占位，含 HOME 模板占位）抛 ValueError（issue #1027）。挡位缺省走 config.speed_gear_travel。"""

    async def go_home(self, speed_gear: SpeedGear | str | None = None) -> bool: ...

    # 抓取 / 放置序列
    async def pick_at(self, target: PickTarget, speeds: PickPlaceSpeeds | None = None) -> bool:
        """在目标位姿吸取：movel 直线到 hover → 垂直下降 → 吸取 → 垂直抬升。
        speeds 三段挡位（hover 接近 / descend 下降 / ascend 抬升），缺省从 AppConfig 三挡读取。"""

    async def place_at(self, target: PickTarget, speeds: PickPlaceSpeeds | None = None,
                       *, tray_key: str | None = None) -> bool:
        """在目标位姿放置：movel 直线到 hover → 垂直下降 → 释放 → 垂直抬升。
        speeds 三段挡位（hover 接近 / descend 下降 / ascend 抬升），缺省从 AppConfig 三挡读取。
        tray_key 传入时叠加槽位经验补偿层（issue #265）；缺省退化为无经验补偿放置。"""

    async def place_oriented_at(self, target: PickTarget, carried: CarriedOrientation,
                                speeds: PickPlaceSpeeds | None = None) -> bool:
        """叠放定向放置（工包 E，issue #1814）：按持块姿态对齐承载块当前观测角；
        与 place_at 共用三段动作单点，位姿合成走 compose_oriented_place_pose（无 tray_key）。"""

    def compute_pick_target(self, target: PickTarget) -> RobotPose:
        """来源区理论抓取位姿；不使用放置校正。"""

    def compute_raw_place_target(self, target: PickTarget) -> RobotPose:
        """目标区未经放置校正的 N 点理论法兰位姿（含垂直度校正，属"原始姿态"一层）。"""

    def compute_place_target(self, target: PickTarget) -> RobotPose:
        """无经验补偿的放置位姿：垂直度 + 放置高度偏移（ADR 0013，人工六自由度 ΔT_mean 已退役）。"""

    def compute_place_target_for_tray(self, target: PickTarget, tray_key: str | None = None) -> RobotPose:
        """完整校正栈合成：垂直度 ∘ 世界 yaw（共享学习）∘ 工具推压 XY ∘ 高度偏移。"""

    def compute_oriented_place_target(self, target: PickTarget, carried: CarriedOrientation) -> RobotPose:
        """叠放定向放置位姿合成（工包 E，issue #1814）：数学单点在 compose_oriented_place_pose。"""

    def set_placement_correction_stack_provider(self, provider) -> None:
        """注入放置校正内存快照读取器。"""

    # I/O 与控制
    async def grip(self) -> bool: ...
    async def release(self) -> bool: ...
    async def light(self, on: bool) -> bool: ...
    async def reset(self) -> None:
        """复位：释放 → 回原点。未连接时跳过（不抛异常）。灯光仅前端手动控制（issue #794）。"""

    async def reset_checked(self, speeds: SpeedGear | str | None = None) -> ResetReceipt:
        """严格复位（工包 F，issue #1815）：连接在场 + HOME 已示教 + RELEASE 回执 +
        回 HOME 返回 + 最终 GETPOSE 容差确认全过才 ResetReceipt.commands_completed=True；
        回执只是命令完成证明不冒充真空释放测量，是 ERROR 停留闩的唯一解除依据。"""
```

### RobotService 兼容默认值与 motion 接线

RobotService 保留旧五项配置作为底层兼容默认值：长距离方法未显式传档案时使用 `speed_gear_travel`，`pick_at` / `place_at` 未传 `PickPlaceSpeeds` 时读取 hover/descend/ascend，`reset()` 未传档案时同样回退 travel。

生产业务运动不依赖这些缺省值。六类 motion flow 从不可变动作分配快照解析档案并显式传给 RobotService；复合抓取/放置一次解析接近、下降、抬升三项并构造 `PickPlaceSpeeds`，继续复用既有安全序列。

### 业务运动档案配置与执行边界（第二阶段）

`src/embodied_agent/motion/` 已实现配置层、组合入口与按流程划分的语义执行层：

- `ACTION_CATALOG` 静态登记 36 项动作，覆盖任务一 2 项、任务二 13 项、Homography 标定 2 项、放置校正 9 项、调试与手动 5 项、恢复与复位 5 项。每项包含稳定动作 ID、流程、中文标签、默认档案、建议上限、风险等级及可选旧配置迁移来源。
- `runtime_config/motion/assignments.json` 使用 `schema_version=1`，保存完整 36 项档案分配、从 1 开始递增的 `revision` 与超建议上限确认。缺项、未知项、非法档案、无效版本或无效 revision 均明确报错。目录变更后首次加载会自动迁移旧文件（丢弃目录外旧键、以默认值补齐缺失键并重写），迁移后仍严格校验。
- 超建议上限确认绑定 `(action_id, selected_profile, recommended_max)` 三元组；动作选择或静态建议上限变化后，旧确认自动失效。保存时若仍有未确认超档动作，整次保存失败。
- `MotionConfigurationRepository.load()` 每次返回 `MotionConfigurationSnapshot`；分配表由只读映射包装，快照不可变。保存必须提交完整分配和 `expected_revision`，版本不一致抛 `RevisionConflictError`，不自动合并或覆盖。
- 保存先写同目录临时文件，读回并执行完整性校验后再原子替换正式文件；成功保存将 `revision` 加一。首次创建可按旧五项 `speed_gear_*` 的真实动作语义生成分配。

- `MotionManager` 每次创建 flow 时从仓库加载一个完整不可变快照。六类 flow 为 `Task1Motion`、`Task2Motion`、`HomographyMotion`、`PlacementMotion`、`ManualMotion`、`RecoveryMotion`；业务层只调用显式语义方法，不传字符串动作 ID。
- 任务一、任务二在任务启动时冻结快照；Homography 与放置校正从会话开始到结束复用同一 flow；普通人工操作和恢复动作每次触发创建新 flow，因此读取最新配置。
- 严格边界由架构测试扫描：除 `motion/` 与 `robot/` 外，生产源码不得直接调用 `move_to`、`move_line_to`、`move_rel`、`rotate_rel`、`goto_waypoint`、`go_home`、`pick_at`、`place_at`、`reset`。位姿、探活、点位就绪和 I/O 读取不在运动边界内。
- 每次业务运动前记录一条最小日志，包含 flow、公开操作、配置 `revision`，以及各动作的 ID、实际档案和是否超出建议上限；复合抓取/放置在同一条日志记录三段映射，不复制 Lua 四参数。

当前 `assignments.json` 已影响上述生产运动，Lua 五档四参数、只读查询协议、REST API 和前端页面均已完成。五档参数与完整业务流程仍需真机验证。

### 运动配置 REST API

`MotionManager.load_configuration()` / `save_configuration()` 是 REST adapter 的配置门面，继续由 `MotionConfigurationRepository` 统一负责完整性、revision、超档确认和原子保存。`RobotService.get_motion_profiles()` 只透传 `RobotClient` 的实时查询，不缓存物理参数，也不参与运动门禁。

| 端点 | 请求 | 成功响应 | 错误语义 |
| --- | --- | --- | --- |
| `GET /api/motion/configuration` | 无 | `revision`、五档 ID、完整 assignments、36 项动作目录及风险/确认状态 | 配置读取失败返回 500 |
| `PUT /api/motion/configuration` | `expected_revision`、完整 `assignments`、确认三元组列表 | 保存后的完整 configuration view | revision 冲突或缺少超档确认返回 409；其他配置错误返回 400 |
| `GET /api/motion/profiles` | 无 | `available=true` 与 Lua 五档四参数 | 查询失败仍返回 200、`available=false`，不影响 configuration |

409 的 `detail.reason` 分别为 `revision_conflict` 和 `override_confirmation_required`。前者附当前 `current_revision`；后者附 `risks`，每项包含 `action_id`、中文 `label`、`selected_profile`、`recommended_max`。profiles 查询失败不使用缓存冒充实时值。

### 运动配置前端

`frontend/src/views/MotionConfigurationView.vue` 注册为 `/motion` 页面，`api.js` 的 `getMotionConfiguration()`、`updateMotionConfiguration(...)`、`getMotionProfiles()` 分别对应上述三条 REST 端点。

- configuration 加载后复制为完整本地草稿，36 项动作按 task1、task2、homography、placement、manual、recovery 六类 flow 分组编辑；Lua 五档四参数以只读表展示。
- “放弃更改”恢复当前已加载配置；保存时提交完整 assignments。超档 409 将全部风险集中到一个确认弹窗，确认后一次提交三元组列表。
- revision 409 保留本地草稿并显示服务端当前 revision，不自动合并；只有用户确认“重新加载”后才覆盖草稿。
- configuration 与 profiles 独立加载和报错；profiles 不可读取只显示不可用，不阻断 configuration 的查看、编辑或保存。

`pick_at` / `place_at` 的抓放高度全部相对工作高度推导（issue #125 撞机修复，旧 `safe_height` / `descend_distance` 绝对值配置已删除）：

1. **movel 直线接近 hover**：hover z = 工作高度 + `AppConfig.hover_clearance`。接近段用 `movel`（直线插值）而非 `movej`（关节空间曲线，轨迹不可预测），保证直上直下。
2. **垂直下降**到工作高度本身；下降/抬升距离 = `hover_clearance`，不再额外下压或主动压缩吸盘弹簧。
3. **吸取 / 释放**后垂直抬升回 hover。

其中工作高度：OpenCV 后端 = 标定层 `anchor_z`（由检测输出携带）；VM 后端 = 配置 `work_z`。最低点（touch_z）在 `_grip_heights()` 中做 Z 下限预检（`_check_z_lower`），抓放通道不再绕过软限幅。

- 软限幅阈值来自 `AppConfig.z_lower_m`；目标预检只校验运动命令的目标位姿，不监控机械臂插值轨迹的瞬态越界。
- `go_home()` / `rotate_rel()` 不受软限幅约束。

Agent 在调用前后可插入视觉检查。

### 正式放置校正栈

- `compute_raw_place_target()`（数学单点 `compose_raw_place_pose`）使用托盘绝对 XYZ 与目标区 `capture_pose` 的 rx/ry 合成 `T_raw`；放置 rz = 目标角（槽实测角）对拍照位姿 rz 的就近对正（issue #1892 / ADR 0029，推翻旧放置侧锁 rz——板 yaw 通道随之从合成退役），随后局部右乘垂直度 ΔR。
- `compute_place_target()` 只含几何层（垂直度 + 放置高度偏移，ADR 0013：人工六自由度 ΔT_mean 已整套退役）；生产 `place_at()` 走 `compute_place_target_for_tray()`，经 `PlacementCorrectionStack`（`compose_place_pose`）集中施加：`T_final = Rz(共享学习 yaw) ⊗ (T_raw ⊗ ΔR)` + 工具推压 XY（所有 yaw 完成后按最终工具朝向转世界系，issue #328）+ 放置高度偏移 Z（合成顺序与每层所有权见 `docs/任务二全流程与误差修正体系.md` §6）。
- 叠放（任务二 M 步）走 `compute_oriented_place_target()` / `place_oriented_at()`（工包 E，issue #1814）：wrap90 角差绕世界 Z 一次施加、pick 后实测抓取姿态整块沿用（不二次施加垂直度）、杯尖偏心回退一次、仅保留几何高度偏移；不消费槽位学习 yaw 与工具推压。
- 各层校正参数由组合根注入 provider，正式放置热路径不读样本文件。
- `pick_at()` 的抓取目标不使用放置校正（仅垂直度与杯尖偏心回退），避免目标区校正污染来源区抓取。

### 全局机械臂运动互斥（MotionControlHub）

`RobotClient` 的锁只保证 TCP 一问一答不串包；`MotionControlHub`（`motion_hub.py`，issue #667）是机械臂运动下发权的唯一裁决者：同一时刻仅一个模块 ID 激活，激活 = 独占全部运动下发权，未激活模块的运动端点一律拒绝（原 `RobotOperationGate` 单例已于期 4c 随调用点迁移完毕删除）。

- `GuiServer` 持有全局单例 hub；模块词表 `MOTION_MODULE_IDS` = `debug` / `homography` / `verticality` / `tool` / `compensation` / `agent`。
- 他人占用时 `activate()` 抛 `MotionBusyError(active_id)`，API 转为 409（报文含当前激活者，前端据此渲染"被谁占用"）；`force=True` 为 debug 页强制接管语义。同一模块重复激活幂等，允许长会话跨多个 REST 请求持有。
- 僵持/断线自动释放（惰性 `reconcile()`，无后台任务）：会话模块判活走 `register_liveness` 注册的活跃回调（服务 `is_active`），debug 模块走页面心跳租约（前端轮询 `GET /motion/active` 续租）；`stale_grace_seconds` 宽限覆盖会话启动窗口。
- 闩锁（工包 F，issue #1815）：Agent ERROR 停留（持块/在途异常）期间 `agent` 模块被 `latch`——force 接管不可绕过、不判死自动释放、`deactivate` 无效；仅显式复位（`reset_checked` 回执成功）后 `unlatch` 解除。
- Agent 任务从启动到任务完成持有（orchestrator `activate("agent")`）；Homography 从 `start` 到 `finish` 持有；标定会话（垂直度、工具等）从会话开始到确认/安全结束持有。标定会话活动时，普通语音/文字任务被拒绝；停止指令转交会话执行安全取消。


## Lua 脚本设计（AUBO 端）

现役脚本：`src/embodied_agent/robot/lua/robot_tcp_server.aubo`（单路吸盘 `T_DI/O_01`）。同目录另有两个变体：`robot_tcp_server_no_suction.aubo`（吸盘/光源 IO 全部模拟，只回 OK 不碰硬件）与 `robot_tcp_server_hold.aubo`（双路吸盘：主路 `T_DI/O_01` + 真空保持阀 `T_DI/O_00`，GRIP/RELEASE 同时驱动两路）。

### 工作模式

1. 调用 `tcp.server.listen(LISTEN_PORT)` 监听 PC 连接。
2. 等待 PC 连入后，应用默认运动档案（启动阶段不改变机械臂位姿）。
3. 进入**命令等待循环**：收一条 → 执行 → 回 `OK` / `ERROR` / `POSE` → 等下一条。
4. PC 断开后关闭当前连接并等待重连，脚本不退出。

### I/O 配置

```lua
SUCTION_IO_TYPE = RobotIOType.RobotToolDO
SUCTION_IO_NAME = "T_DI/O_01"

LIGHT_IO_TYPE = RobotIOType.RobotBoardUserDO
LIGHT_IO_NAME = "U_DO_00"
```

### 关键命令处理

- `MOVEJ` / `MOVEL`：解析位姿 → `get_target_pose` 求逆解 → 调用 `move_joint` / `move_line`；IK 失败回 `ERROR,IK_FAIL`。
- `MOVE_REL`：取当前位姿加 `dx,dy,dz` 后直线运动。
- `ROTATE_REL`：当前 RPY 加 `droll,dpitch,dyaw`，转回四元数后求逆解直线运动。
- `DESCEND` / `ASCEND`：等价于 `MOVE_REL(0, 0, ±distance)`。
- `GRIP` / `RELEASE`：设置 Tool DO。
- `LIGHT_ON` / `LIGHT_OFF`：设置 User DO。
- `GETPOSE`：返回 `POSE,x,y,z,qw,qx,qy,qz`（必有回执）。
- `GET_MOTION_PROFILES`：按固定档位顺序返回 Lua `MOTION_PROFILES` 表中的四项参数，只读且无运动副作用。
- `STOP`：`pcall(robot_fast_stop)` 后回 `OK`（Lua 侧实现属实；PC 已不发（#75），仅仿真侧扩展命令）。
- 未知命令回 `ERROR,UNKNOWN_CMD`，参数错误回 `ERROR,BAD_ARGS`。


## AUBO 离线联调（simulator robot_server）

离线联调替身 `tools/aubo_smoke_server` 已退役删除（issue #681），AUBO 侧的离线联调/测试改用
仿真机械臂 TCP 服务端 `src/simulator/net/robot_server.py`。它与现役 `robot_tcp_server.aubo`
**同角色**（机器人做 TCP 服务端），协议为现役协议的严格超集（含 `MOVEJ`/`MOVEL`/`MOVE_REL`/
`ROTATE_REL`/`DESCEND`/`ASCEND`/`GRIP`/`RELEASE`/`GETPOSE` 等），并带真运动时长与真吸盘物理，
用于无真机时离线跑通任务流程。

启动方式：

- 一键启动：`uv run embodied-sim`（默认监听 `127.0.0.1:8888`，详见 `src/simulator/README.md`）。
- 编程式拉起：测试内调用 `create_robot_server(world, host, port)` 直接构造，独立于 `embodied-sim` 启动。


## 异常处理

| 异常 | 检测方式 | 处理 |
|------|----------|------|
| AUBO 未连接 | `establish()` 返回 `False` 或 `probe()` 失败 | GUI 告警，检查网线 / Lua 是否启动 |
| 命令执行失败 | 收到 `ERROR,reason` | 抛 `RobotCommandError`，Agent 决定是否重试/跳过 |
| IK 失败 | `ERROR,IK_FAIL` | 目标超出工作范围，跳过该任务 |
| 通信超时 | 30s 无响应 | 关闭连接并进入冷却，命令不自动重试 |
| 连接断开 | recv 返回空 | 关闭连接并进入冷却；冷却结束后才允许下一条命令锁内惰性重连 |
| `GETPOSE` 失败 | 收到 `ERROR,*` | 抛 `RobotCommandError`，与命令方法一致 |
| 运动互斥冲突 | `MotionBusyError` | 拒绝新流程/API 返回 409，当前持有者继续完成或安全取消；闩锁期间须显式复位解锁 |
| 任务停止后恢复 | Agent 判断 | 先停止当前任务，再调用 `reset()`：释放 → 回原点（灯光不动，仅前端手动控制，issue #794） |


## 文件结构

```
src/embodied_agent/robot/
├── __init__.py
├── client.py               # RobotClient（asyncio TCP 客户端 + 原子命令收发）
├── service.py              # RobotService（高阶方法：点位、抓放、复位、严格复位）
├── motion_hub.py           # MotionControlHub（跨业务流程的运动下发权唯一裁决者，issue #667）
├── waypoint.py             # WaypointManager（命名点位示教与持久化）
├── placement/              # 放置位姿合成域子包（校正栈与纯合成，零转发层）
│   ├── composition.py      # PlacementCorrectionStack + compose_*_place_pose 纯合成
│   └── math.py             # PickTarget / CarriedOrientation / 就近对正 / 杯尖偏心回退
└── lua/
    ├── robot_tcp_server.aubo          # 现役 Lua 脚本（机器人做 TCP 服务端，单路吸盘）
    ├── robot_tcp_server_no_suction.aubo  # 吸盘/光源 IO 全模拟变体（不碰硬件）
    └── robot_tcp_server_hold.aubo     # 双路吸盘变体（主路 + 真空保持阀）

src/embodied_agent/motion/
├── configuration.py       # 动作目录、不可变快照与原子持久化
├── executor.py            # MotionManager：按生命周期创建 flow
├── flows/                 # task1/task2/homography/placement/manual/recovery
└── optical_centering.py   # 光心归中能力件（issue #670/#673）

src/simulator/net/
└── robot_server.py         # 仿真机械臂 TCP 服务端（离线联调，取代已退役的 tools/aubo_smoke_server）
```


## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 任务 | `Task1Motion` / `Task2Motion` | 按任务快照执行移动、抓放与回原点 |
| `AgentOrchestrator` | `RecoveryMotion` | 停止、复位或异常后恢复 |
| `HomographySweepService` | `HomographyMotion` + `robot_service.get_pose()` | 按会话快照扫点；位姿读取直接走 RobotService |
| 调试路由 | `ManualMotion` / `RecoveryMotion` | 每次请求读取最新配置后执行人工移动或回原点 |
| `motion/flows/*` | RobotService 运动方法 | 严格运动边界内唯一生产调用方 |
| GUI / Agent / 标定服务 | `MotionControlHub` | 跨流程互斥机械臂运动下发（activate/require/闩锁） |
| GUI / Config | `robot_client.apply_config(...)` | 热更新连接参数（断开即惰性重连） |
| GUI | `robot_client.probe()` | 连接状态检查 |
| `Config` | 提供 `robot_host` / `robot_port` / `timeout` | 初始化 |


## Mock 方案

```python
class MockRobotClient:
    """模拟机械臂，立即返回 OK（仅用于单元测试，不继承 RobotClient）。"""

    async def move_joint(self, *args) -> bool:
        print(f"[Robot Mock] MOVEJ → {args}")
        return True

    async def get_pose(self) -> RobotPose:
        return RobotPose(x=0.3, y=-0.2, z=0.15)

    async def grip(self) -> bool:
        print("[Robot Mock] GRIP")
        return True
```
