# 机械臂模块详细设计

> ⚠️ **实现演进说明（2026-07-26）**：本文档已按当前代码（`src/embodied_agent/robot/`、`tools/aubo_smoke_server/main.py`、`src/embodied_agent/cli.py`）全面重写。当前实现为 **asyncio 原生 + RobotClient / RobotService 双层架构**：`RobotClient` 负责 TCP 连接与原子命令收发，`RobotService` 负责点位查表与高阶抓放序列。协议字段、类名、方法签名以代码为准。

> ⚠️ **实现演进说明（2026-08-02）**：抓放终点改为标定工作高度本身，不再叠加 `pick_press_offset` 或任何固定下压；正式放置在 `T_raw` 上应用六自由度放置校正内存快照。新增 `RobotOperationGate`，在 Agent 任务、Homography 会话、放置校正会话与调试请求之间提供全局独占租约。

> ⚠️ **实现演进说明（2026-08-03，第二阶段）**：新增 `MotionManager` 与六类业务 flow，任务、标定、调试和恢复运动均通过严格 `motion` 边界执行，并绑定动作分配快照。Lua 档案与只读协议在下述第三阶段接续完成。

> ⚠️ **实现演进说明（2026-08-03，第三阶段）**：Lua 五档四参数和只读 `GET_MOTION_PROFILES` 协议已实现，`RobotClient.get_motion_profiles()` 负责严格解析。Lua 是物理参数唯一事实来源，PC 不复制、保存或编辑这些参数；REST API 在下述第四阶段接续完成。

> ⚠️ **实现演进说明（2026-08-03，第四阶段）**：运动配置 REST API 已接入，配置读写经 `MotionManager` 门面，Lua 参数查询经 RobotService 只读透传；页面在下述第五阶段接续完成。

> ⚠️ **实现演进说明（2026-08-03，第五阶段）**：`/motion` 运动配置页面已接入三条 REST 端点，支持完整草稿、六流程 36 项动作编辑、Lua 参数只读展示、放弃、集中超档确认和 revision 冲突人工重载。剩余工作仅为真机验证。

> ⚠️ **实现演进说明（2026-08-05，issue #240）**：实验性"任务二识别调试"已删除，`ColorDebugMotion` 与 9 项 `color_debug.*` 动作随之移除，动作目录收敛为六类 36 项；仓库加载时对旧现场文件做一次性迁移（丢弃目录外旧键、补齐缺失键），其余流程不受影响。


## 概述

AUBO 机械臂运行 Lua 脚本（AUBOScript），与 PC Agent 通过 TCP 通信，采用**命令-响应、LF 分帧**的文本协议。

**核心原则：Lua 只执行原子运动命令，Agent 编排所有逻辑。**

- Lua = 命令执行器（收一条 → 动一下 → 回 OK / ERROR / POSE）
- Agent = 决策者（决定运动顺序、插入视觉检查、错误处理）
- 吸盘由 Agent 通过 `GRIP` / `RELEASE` 命令控制
- 光源由 Agent 通过 `LIGHT_ON` / `LIGHT_OFF` 命令控制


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
| 急停 | `STOP\n` | 立即停止所有运动 |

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

    # ─── 快捷运动 / I/O / 查询 / 控制 ───

    async def go_home(self, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool: ...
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
                 config: AppConfig, transform: CoordinateTransform, logger=None):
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
    async def get_pose(self) -> RobotPose: ...

    # 点位运动
    @property
    def calibration_gear(self) -> str: ...

    async def goto_waypoint(self, name: str, speed_gear: SpeedGear | str | None = None) -> bool:
        """按命名点位查表后 move_to。点位不存在抛 KeyError。挡位缺省走 config.speed_gear_travel。"""

    async def go_home(self, speed_gear: SpeedGear | str | None = None) -> bool: ...

    # 抓取 / 放置序列
    async def pick_at(self, target: PickTarget, speeds: PickPlaceSpeeds | None = None) -> bool:
        """在目标位姿吸取：movel 直线到 hover → 垂直下降 → 吸取 → 垂直抬升。
        speeds 三段挡位（hover 接近 / descend 下降 / ascend 抬升），缺省从 AppConfig 三挡读取。"""

    async def place_at(self, target: PickTarget, speeds: PickPlaceSpeeds | None = None) -> bool:
        """在目标位姿放置：movel 直线到 hover → 垂直下降 → 释放 → 垂直抬升。
        speeds 三段挡位（hover 接近 / descend 下降 / ascend 抬升），缺省从 AppConfig 三挡读取。"""

    def compute_pick_target(self, target: PickTarget) -> RobotPose:
        """来源区理论抓取位姿；不使用放置校正。"""

    def compute_raw_place_target(self, target: PickTarget) -> RobotPose:
        """目标区未经放置校正的 N 点理论法兰位姿。"""

    def compute_place_target(self, target: PickTarget) -> RobotPose:
        """正式放置位姿：T_final = T_raw * ΔT_mean。"""

    def set_placement_correction_provider(self, provider) -> None:
        """注入放置校正内存快照读取器。"""

    # I/O 与控制
    async def grip(self) -> bool: ...
    async def release(self) -> bool: ...
    async def light(self, on: bool) -> bool: ...
    async def reset(self) -> None:
        """复位：释放 → 关灯 → 回原点。未连接时跳过（不抛异常）。"""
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

### 正式放置校正内存快照

- `compute_raw_place_target()` 使用托盘绝对 XYZ 与目标区 `capture_pose` 的完整 RPY 合成 `T_raw`。
- `compute_place_target()` 读取注入的 `PlacementCorrectionService.current_correction()`，计算 `T_final = T_raw * ΔT_mean`。
- `current_correction()` 只返回内存中的不可变 `RigidCorrection` 快照，正式放置热路径不读样本文件、不扫描 Homography 目录。
- 样本启停/删除以及基础标定变更后由校正服务显式刷新快照；没有有效样本时使用单位校正并记录 warning。
- `pick_at()` 的抓取目标不使用放置校正，避免目标区校正污染来源区抓取。

### 全局机械臂操作租约

`RobotClient` 的锁只保证 TCP 一问一答不串包；`RobotOperationGate` 进一步保证不同业务流程不会交错下发一整段机械臂动作。

- `GuiServer` 持有全局单例 gate；owner 包括 `agent`、`homography`、`placement`，调试路由为每个请求使用独立 `debug:*` owner。
- 同一 owner 重复 `acquire()` 幂等，允许长会话跨多个 REST 请求持有；其他 owner 获取时抛 `RobotOperationBusyError`，API 转为 409。
- Agent 任务从启动到任务完成持有租约；Homography 从 `start` 到 `finish` 持有；放置校正从开始到确认/安全结束持有，恢复确认态仍保持占用。
- 调试请求只在单次请求期间持有。放置校正活动时，普通语音/文字任务被拒绝；停止指令转交校正会话执行安全取消。


## Lua 脚本设计（AUBO 端）

现役脚本：`src/embodied_agent/robot/lua/robot_tcp_server.aubo`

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
- `STOP`：`pcall(robot_fast_stop)` 后回 `OK`。
- 未知命令回 `ERROR,UNKNOWN_CMD`，参数错误回 `ERROR,BAD_ARGS`。


## AUBO 冒烟服务端（离线联调）

路径：`tools/aubo_smoke_server/main.py`

与现役 `robot_tcp_server.aubo` **同角色**（机器人做 TCP 服务端），协议一致，用于无真机时离线跑通任务流程。

```python
@dataclass
class ArmState:
    pose: list[float]            # 当前位姿
    lock: threading.Lock
```

### 行为

| 命令 | 冒烟服务端行为 |
|------|----------------|
| `MOVEJ` / `MOVEL` | 把内部 `state.pose` 设为目标值 |
| `MOVE_REL` | `x/y/z` 累加 |
| `DESCEND` / `ASCEND` | `z` 减 / 加 |
| `ROTATE_REL` | 仅打印确认，姿态不变（调试不做四元数乘法） |
| `GETPOSE` | 返回 `POSE,...`（必有回执） |
| 其他 | 与真机一致回 `OK` |

### CLI 启动

```bash
uv run embodied-agent debug robot [OPTIONS]
```

选项：

| 选项 | 说明 |
|------|------|
| `--host` | 监听地址（默认 `0.0.0.0`） |
| `--port` | 监听端口（默认 `8888`） |
| `--pose X,Y,Z` 或 `--pose X,Y,Z,qw,qx,qy,qz` | 启动位姿（默认 `0.3,-0.2,0.15`） |
| `--latency SECONDS` | 运动命令响应前 sleep，模拟机械臂运动耗时 |
| `--error-cmd CMD` | 指定命令恒回 `ERROR,INJECTED`（如 `MOVEJ`） |


## 异常处理

| 异常 | 检测方式 | 处理 |
|------|----------|------|
| AUBO 未连接 | `establish()` 返回 `False` 或 `probe()` 失败 | GUI 告警，检查网线 / Lua 是否启动 |
| 命令执行失败 | 收到 `ERROR,reason` | 抛 `RobotCommandError`，Agent 决定是否重试/跳过 |
| IK 失败 | `ERROR,IK_FAIL` | 目标超出工作范围，跳过该任务 |
| 通信超时 | 30s 无响应 | 关闭连接并进入冷却，命令不自动重试 |
| 连接断开 | recv 返回空 | 关闭连接并进入冷却；冷却结束后才允许下一条命令锁内惰性重连 |
| `GETPOSE` 失败 | 收到 `ERROR,*` | 抛 `RobotCommandError`，与命令方法一致 |
| 操作租约冲突 | `RobotOperationBusyError` | 拒绝新流程/API 返回 409，当前持有者继续完成或安全取消 |
| 任务停止后恢复 | Agent 判断 | 先停止当前任务，再调用 `reset()`：释放 → 关灯 → 回原点 |


## 文件结构

```
src/embodied_agent/robot/
├── __init__.py
├── client.py               # RobotClient（asyncio TCP 客户端 + 原子命令收发）
├── service.py              # RobotService（高阶方法：点位、抓放、复位）
├── operation_gate.py       # RobotOperationGate（跨业务流程的全局机械臂独占租约）
├── speed.py                # SpeedGear 五挡速度枚举 + PickPlaceSpeeds 抓放三挡 + 规范化
├── pose.py                 # RobotPose 数据类 + RPY/四元数转换
├── waypoint.py             # WaypointManager（命名点位示教与持久化）
└── lua/
    └── robot_tcp_server.aubo  # 现役 Lua 脚本（机器人做 TCP 服务端）

src/embodied_agent/motion/
├── configuration.py       # 动作目录、不可变快照与原子持久化
├── executor.py            # MotionManager：按生命周期创建 flow
└── flows/                 # task1/task2/homography/placement/manual/recovery

tools/aubo_smoke_server/
└── main.py                 # 状态化位姿冒烟服务端（离线联调）
```


## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 任务 | `Task1Motion` / `Task2Motion` | 按任务快照执行移动、抓放与回原点 |
| `AgentOrchestrator` | `RecoveryMotion` | 停止、复位或异常后恢复 |
| `HomographySweepService` | `HomographyMotion` + `robot_service.get_pose()` | 按会话快照扫点；位姿读取直接走 RobotService |
| `PlacementCorrectionService` | `PlacementMotion` + RobotService 非运动接口 | 按会话快照抓放/点动，并维护放置校正内存快照 |
| 调试路由 | `ManualMotion` / `RecoveryMotion` | 每次请求读取最新配置后执行人工移动或回原点 |
| `motion/flows/*` | RobotService 运动方法 | 严格运动边界内唯一生产调用方 |
| GUI / Agent / 标定服务 | `RobotOperationGate` | 跨流程互斥机械臂操作 |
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
