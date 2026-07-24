# 机械臂模块详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。


## 概述

AUBO 机械臂运行 Lua 脚本（AUBOScript），与 PC Agent 通过 TCP 通信。支持两种连接方向（见下节）。

**核心原则：Lua 只执行原子运动命令，Agent 编排所有逻辑。**

- Lua = 命令执行器（收一条 → 动一下 → 回 OK/ERROR）
- Agent = 决策者（决定运动顺序、插入视觉检查、错误处理）
- 吸盘由 Agent 通过命令控制（GRIP/RELEASE）

## 连接模式

PC 与机械臂的 TCP 连接方向可配置（`config.robot_mode`），两种模式都基于脚本接口手册第 10 章的 TCP 接口：

| 模式 | `robot_mode` | PC 角色 | Lua 角色 | Lua 脚本 | 手册接口 |
|------|-------------|---------|----------|----------|----------|
| 默认 | `server` | TCP 服务端（监听 8888） | TCP 客户端（主动连接 PC） | `command_server.aubo` | 10.3 `tcp.client` |
| 反向 | `client` | TCP 客户端（主动连接臂） | TCP 服务端（监听） | `command_server_listen.aubo` | 10.2 `tcp.server` |

- **`server` 模式（默认）**：PC 先 `listen`，Lua 脚本 `tcp.client.connect` 到 PC。此时 Lua 脚本的 `SERVER_IP` 必须填 PC 的 IP。`config.robot_host` 不参与连接（PC 绑 `0.0.0.0`）。
- **`client` 模式（反向）**：Lua 脚本 `tcp.server.listen` 监听，PC 主动连接。此时 `config.robot_host` 为机械臂 IP，PC 连接到 `robot_host:robot_port`。

两种模式命令协议完全相同（命令-响应、LF 分帧），仅 TCP 发起方向不同。`RobotClient.establish()` 按 `mode` 自动选择 `start_server()`（监听）或 `connect_to_robot()`（主动连接）。

> 选哪种取决于现场网络：若机械臂 IP 固定且 PC 方便监听，用默认 `server`；若希望 PC 主动连臂（臂 IP 固定），用 `client`。

## 与旧脚本的区别

| 旧脚本（aubo_pe） | 新设计 |
|---|---|
| AUBO 主动发 CAPTURE 请求 | PC 主动下发命令 |
| PC 一次给两个坐标，Lua 跑完 7 步 | PC 逐步下发原子命令 |
| Lua 自己编排运动序列 | Agent 编排，Lua 只执行 |
| 不控制吸盘 | 支持 GRIP/RELEASE |
| 无法中途插入检查 | 每步之间 Agent 可插入视觉/判断 |

## TCP 协议

### 基本规则

- AUBO 是 TCP **客户端**，PC 是 TCP **服务端**（端口 8888）
- 报文以 LF（`\n`）结尾，兼容 CRLF
- 纯 ASCII
- 命令-响应模式：PC 发一条 → AUBO 执行 → 回一条
- 最大帧长 512 字节

### 命令表（PC → AUBO）

| 命令 | 格式 | 说明 |
|------|------|------|
| 关节运动（绝对） | `MOVEJ,x,y,z,qw,qx,qy,qz\n` | 关节插值到目标位姿 |
| 直线运动（绝对） | `MOVEL,x,y,z,qw,qx,qy,qz\n` | 直线插值到目标位姿 |
| 相对平移 | `MOVE_REL,dx,dy,dz\n` | 相对当前位置平移（米） |
| 相对旋转 | `ROTATE_REL,droll,dpitch,dyaw\n` | 相对当前姿态旋转（弧度） |
| 下降 | `DESCEND,distance\n` | 从当前位置直线下降 N 米 |
| 上升 | `ASCEND,distance\n` | 从当前位置直线上升 N 米 |
| 回原点 | `HOME\n` | 关节运动回预设原点（拍照位） |
| 吸盘吸取 | `GRIP\n` | 开启吸盘 |
| 吸盘释放 | `RELEASE\n` | 关闭吸盘 |
| 查询位姿 | `GETPOSE\n` | 返回当前末端位姿 |
| 设置速度 | `SPEED,value\n` | 设置末端速度（m/s） |
| 光源开 | `LIGHT_ON\n` | DO_00 = 1 |
| 光源关 | `LIGHT_OFF\n` | DO_00 = 0 |
| 急停 | `STOP\n` | 立即停止所有运动 |

### 响应表（AUBO → PC）

| 响应 | 格式 | 说明 |
|------|------|------|
| 成功 | `OK\n` | 命令执行完成 |
| 位姿回复 | `POSE,x,y,z,qw,qx,qy,qz\n` | GETPOSE 的回复 |
| 错误 | `ERROR,reason\n` | 执行失败（IK 失败、超限等） |

### 坐标系统

- 位置：米（m），机器人 Base 坐标系
- 姿态：四元数（qw, qx, qy, qz）
- 相对移动：米（m）
- 相对旋转：弧度（rad）
- 速度：米/秒（m/s）

## RobotClient — PC 端控制类

```python
class RobotClient:
    """AUBO 机械臂 TCP 控制客户端。
    
    PC 作为 TCP 服务端，等待 AUBO 连接。
    每个方法 = 一个原子命令，发送后等待响应。
    """

    def __init__(self, host: str, port: int, timeout: float = 30.0):
        """初始化。host/port 从 config 读取。"""

    # ─── 连接管理 ───

    def start_server(self) -> bool:
        """启动 TCP 服务端，等待 AUBO 连接。"""

    def disconnect(self):
        """断开连接。"""

    @property
    def is_connected(self) -> bool:
        """AUBO 是否已连接。"""

    # ─── 绝对运动 ───

    def move_joint(self, x: float, y: float, z: float,
                   qw: float, qx: float, qy: float, qz: float) -> bool:
        """关节运动到绝对位姿。"""

    def move_line(self, x: float, y: float, z: float,
                  qw: float, qx: float, qy: float, qz: float) -> bool:
        """直线运动到绝对位姿。"""

    # ─── 相对运动 ───

    def move_rel(self, dx: float, dy: float, dz: float) -> bool:
        """相对当前位置平移（米）。"""

    def rotate_rel(self, droll: float, dpitch: float, dyaw: float) -> bool:
        """相对当前姿态旋转（弧度）。"""

    def descend(self, distance: float) -> bool:
        """从当前位置直线下降 N 米。"""

    def ascend(self, distance: float) -> bool:
        """从当前位置直线上升 N 米。"""

    # ─── 快捷运动 ───

    def go_home(self) -> bool:
        """关节运动回原点（拍照位）。"""

    # ─── I/O 控制 ───

    def grip(self) -> bool:
        """吸盘吸取。"""

    def release(self) -> bool:
        """吸盘释放。"""

    def light_on(self) -> bool:
        """开启光源。"""

    def light_off(self) -> bool:
        """关闭光源。"""

    # ─── 查询 ───

    def get_pose(self) -> RobotPose:
        """获取当前末端位姿。"""

    # ─── 控制 ───

    def set_speed(self, speed: float) -> bool:
        """设置末端速度 (m/s)。"""

    def stop(self) -> bool:
        """急停。"""
```

### RobotPose 数据类

```python
class RobotPose:
    """机器人末端位姿。"""

    def __init__(self, x: float, y: float, z: float,
                 qw: float = 1.0, qx: float = 0.0,
                 qy: float = 0.0, qz: float = 0.0):
        self.x = x
        self.y = y
        self.z = z
        self.qw = qw
        self.qx = qx
        self.qy = qy
        self.qz = qz

    def to_command_args(self) -> str:
        """转为命令参数字符串：x,y,z,qw,qx,qy,qz"""
        return f"{self.x},{self.y},{self.z},{self.qw},{self.qx},{self.qy},{self.qz}"
```

## Lua 脚本设计（AUBO 端）

### 工作模式

Lua 脚本启动后：
1. 连接 PC 服务端（`tcp.client.connect`）
2. 记录当前位姿为 HOME（原点）
3. 进入**命令等待循环**：收一条 → 执行 → 回 OK/ERROR → 等下一条
4. 收到 `STOP` 或断连时退出

### Lua 伪代码

```lua
-- 连接 PC
tcp.client.connect(SERVER_IP, SERVER_PORT)

-- 记录原点
home_joint = get_current_waypoint().joint

-- 命令循环
while true do
    cmd = receive_message()  -- LF 分帧接收
    if cmd == nil then break end

    fields = string.split(cmd, ",")
    command = fields[1]

    if command == "MOVEJ" then
        -- 解析 x,y,z,qw,qx,qy,qz → 求逆解 → move_joint
        result = get_target_pose({x,y,z}, {qw,qx,qy,qz}, false)
        if result then move_joint(result, true); send("OK")
        else send("ERROR,IK_FAIL") end

    elseif command == "MOVEL" then
        -- 解析 → 求逆解 → move_line
        ...

    elseif command == "MOVE_REL" then
        -- 获取当前位姿 → 加上 dx,dy,dz → move_line
        ...

    elseif command == "DESCEND" then
        -- 当前 z - distance → move_line 直线下降
        ...

    elseif command == "ASCEND" then
        -- 当前 z + distance → move_line 直线上升
        ...

    elseif command == "HOME" then
        move_joint(home_joint, true); send("OK")

    elseif command == "GRIP" then
        -- 控制吸盘 I/O
        set_tool_output(0, true); send("OK")

    elseif command == "RELEASE" then
        set_tool_output(0, false); send("OK")

    elseif command == "GETPOSE" then
        wp = get_current_waypoint()
        send(string.format("POSE,%f,%f,%f,%f,%f,%f,%f",
            wp.pos.x, wp.pos.y, wp.pos.z,
            wp.ori.w, wp.ori.x, wp.ori.y, wp.ori.z))

    elseif command == "SPEED" then
        set_end_maxvelc(tonumber(fields[2])); send("OK")

    elseif command == "LIGHT_ON" then
        set_digital_output(0, true); send("OK")

    elseif command == "LIGHT_OFF" then
        set_digital_output(0, false); send("OK")

    elseif command == "STOP" then
        -- 急停
        ...
    end
end
```

## Agent 编排示例：一次完整抓取

```python
# Agent 编排一次"抓红方块放到黄托盘"
def pick_and_place(robot: RobotClient, block_pose: RobotPose, tray_pose: RobotPose):
    safe_z = 0.15  # 安全高度（米）

    # 1. 移动到方块上方
    robot.move_joint(block_pose.x, block_pose.y, safe_z, *ORIENTATION)

    # 2. 下降到方块
    robot.descend(DESCEND_DISTANCE)

    # 3. 吸取
    robot.grip()

    # 4. 抬升
    robot.ascend(DESCEND_DISTANCE)

    # 5. （可选）拍照确认吸住了 → Agent 调用视觉检查

    # 6. 移动到托盘上方
    robot.move_joint(tray_pose.x, tray_pose.y, safe_z, *ORIENTATION)

    # 7. 下降到托盘
    robot.descend(DESCEND_DISTANCE)

    # 8. 释放
    robot.release()

    # 9. 抬升
    robot.ascend(DESCEND_DISTANCE)

    # 10. 回原点
    robot.go_home()
```

## 异常处理

| 异常 | 检测方式 | 处理 |
|------|----------|------|
| AUBO 未连接 | start_server 超时 | GUI 告警，检查网线/Lua 是否启动 |
| 命令执行失败 | 收到 ERROR,reason | 记录日志，Agent 决定是否重试/跳过 |
| IK 失败 | ERROR,IK_FAIL | 目标超出工作范围，跳过该任务 |
| 通信超时 | 30s 无响应 | 发送 STOP，标记连接异常 |
| 连接断开 | recv 返回空 | 尝试等待重连，超时则报错 |
| 急停后恢复 | Agent 判断 | 发送 HOME 回原点，重新评估状态 |

## 文件结构

```
src/embodied_agent/robot/
├── __init__.py
├── client.py               # RobotClient（TCP 服务端 + 命令发送）
├── pose.py                 # RobotPose 数据类
└── lua/
    └── command_server.aubo  # 新版 Lua 脚本（命令-响应模式）
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 | `robot.move_joint(...)` | 移动到目标上方 |
| Agent 主控 | `robot.descend(...)` / `robot.ascend(...)` | 下降/抬升 |
| Agent 主控 | `robot.grip()` / `robot.release()` | 吸取/释放方块 |
| Agent 主控 | `robot.get_pose()` | 拍照时记录位姿（坐标转换用） |
| Agent 主控 | `robot.go_home()` | 回拍照位 |
| Agent 主控 | `robot.stop()` | 紧急停止 |
| 视觉模块 | 需要 `robot.get_pose()` 的结果 | 坐标转换 |
| Config | 提供 host/port/timeout | 初始化 |

## Mock 方案

```python
class MockRobotClient(RobotClient):
    """模拟机械臂，立即返回 OK。"""

    def move_joint(self, *args) -> bool:
        print(f"[Robot Mock] MOVEJ → {args}")
        return True

    def get_pose(self) -> RobotPose:
        return RobotPose(x=0.3, y=-0.2, z=0.15)

    def grip(self) -> bool:
        print("[Robot Mock] GRIP")
        return True
```
