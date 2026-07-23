# Biaoding（九点标定）工程文档

## 概述

本目录是 **AUBO 机械臂九点标定** 工程文件，用于与 **Vision Master** 视觉系统配合，实现机器人手眼标定。通过 TCP 通信，机器人将各标定点的坐标发送给视觉系统，由 Vision Master 计算标定结果。

---

## 目录结构

```
Biaoding/
├── project/                    # 工程核心文件
│   ├── database/               # 机器人配置数据库（.db）
│   ├── script/                 # AUBO 机械臂 Lua 脚本（.aubo）
│   ├── interfaces              # 网络接口配置文件
│   ├── plugins/                # 插件配置
│   │   └── Modbus/             # Modbus 通信插件
│   └── project/
│       └── Biaoding_OK/        # 主标定程序
│           ├── main.aubo       # 主程序脚本（Lua）
│           └── main.xml        # 主程序流程定义（Move、TCP 通信等）
├── bt/                         # 调试回溯文件
│   ├── backtrace_aubope        # AUBO PE 进程回溯
│   └── backtrace_server        # 服务端进程回溯
└── log/                        # 运行日志
    ├── clientlog/logfiles/     # 机械臂客户端日志
    ├── serverlog/logfiles/     # 服务端日志
    ├── syslog/log/             # 系统日志
    └── serverdb/               # 服务端数据库日志
```

---

## 各模块详细说明

### 1. `project/script/` — AUBO 脚本文件（13个）

#### 1.1 `run.aubo` — 主控接收脚本

- **功能**：作为 TCP 客户端连接到 Vision Master 服务器（`192.168.1.102:8800`），循环等待接收标定结果
- **工作流程**：
  1. 连接 TCP 服务器
  2. 发送 `"OK"` 确认连接就绪
  3. 循环接收服务器下发的指令，按逗号分割解析
  4. 收到 `"run,<offset>"` 后，将 offset 写入全局变量 `V_D_offset`，并置位 `V_B_run = true`

#### 1.2 `send_positionX.aubo` — 坐标发送脚本（11个）

每个脚本通过 TCP 将当前机械臂末端坐标发送给 Vision Master，格式为 `CAL;<索引>;<X>;<Y>\r\n`。

| 脚本文件 | IP 地址 | 端口 | 对应标定点 | 索引 (idx) |
|---------|---------|------|-----------|-----------|
| `send_position.aubo` | 192.168.1.150 | 8888 | 基础模板 | - |
| `send_position0.aubo` | 192.168.35.34 | 8000 | 点 0 | 0 |
| `send_position1.aubo` | 192.168.35.34 | 8001 | 点 1 | 1 |
| `send_position2.aubo` | 192.168.35.34 | 8002 | 点 2 | 2 |
| `send_position3.aubo` | 192.168.35.34 | 8003 | 点 3 | 3 |
| `send_position4.aubo` | 192.168.35.34 | 8004 | 点 4 | 4 |
| `send_postion3.aubo` | 192.168.35.34 | 8005 | 点 5 | 5 |
| `send_postion4.aubo` | 192.168.35.34 | 8006 | 点 6 | 6 |
| `send_posion5.aubo` | 192.168.35.34 | 8007 | 点 7 | 7 |
| `send_posion6.aubo` | 192.168.35.34 | 8008 | 点 8 | 8 |
| `send_position7.aubo` | 192.168.35.34 | 8009 | 点 7（备用） | 7 |
| `send_position8.aubo` | 192.168.35.34 | 8010 | 点 8（备用） | 8 |
| `send_position9.aubo` | 192.168.35.34 | 8000 | 点 9 | 9 |

> **注意**：部分脚本文件名有拼写差异（`posion` vs `position`），实际功能相同。

**通用工作流程**（以 `send_position9` 为例）：

```lua
-- 1. 建立 TCP 客户端连接
tcp.client.connect(ip, port)

-- 2. 获取当前机器人路径点
realpoint = get_current_waypoint()

-- 3. 提取 X、Y 坐标，格式化为 "CAL;IDX;X;Y\r\n"
coord = string.format("CAL;%d;%.3f;%.3f", idx, posx, posy)
sendpos = coord .. string.char(13) .. string.char(10)

-- 4. 通过 TCP 发送给视觉系统
tcp.client.send_str_data(ip, port, sendpos)

-- 5. 等待服务器确认 "ok"，若收到 "match_fail" 则退出
rec = tcp.client.recv_str_data(ip, port)
while (rec ~= "ok") do
    if (rec == "match_fail") then return end
    rec = tcp.client.recv_str_data(ip, port)
end
```

**Vision Master 通信协议**：

| 方向 | 格式 | 说明 |
|------|------|------|
| 机械臂 → VM | `CAL;<索引>;<X>;<Y>\r\n` | 发送标定点坐标，X/Y 保留 3 位小数 |
| VM → 机械臂 | `ok` | 标定点识别成功 |
| VM → 机械臂 | `match_fail` | 标定点匹配失败 |

---

### 2. `project/database/` — 配置数据库（10个 .db 文件）

| 数据库文件 | 用途说明 |
|-----------|---------|
| `config_info.db` | 机器人基本配置信息 |
| `tool_coord_param.db` | 工具坐标系参数 |
| `tool_io_config.db` | 工具 IO 配置 |
| `fixed_pose.db` | 固定姿态数据 |
| `io_initpos.db` | IO 初始化位置 |
| `joint_offset.db` | 关节偏移量 |
| `security_config.db` | 安全配置（碰撞检测、限位等） |
| `system_info.db` | 系统信息 |
| `authority.db` | 权限管理 |
| `variable.db` | 全局变量存储 |

---

### 3. `project/interfaces` — 网络接口配置

配置机械臂控制器的静态 IP 地址：

```
auto lo
iface lo inet loopback

auto eth0
iface eth0 inet static
address 192.168.35.35
netmask 255.255.255.0
```

---

### 4. `project/plugins/Modbus/` — Modbus 通信插件

| 文件 | 说明 |
|------|------|
| `Database/modbus.db` | Modbus 配置数据库 |
| `Database/modbusSlave.conf` | Modbus RTU 从站配置（9600-8-N-1，设备 `/dev/ttyS2`） |

> Modbus 插件配置了 128 个数字输出、64 个寄存器输出，支持 RTU 从站和 TCP Server 模式，默认均未启用。

---

### 5. `project/project/Biaoding_OK/` — 主标定程序

这是 AUBO 机器人控制器的工程主程序，实现自动化九点标定。

#### 5.1 关键全局变量

| 变量名 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `V_D_X` | number | 0.01 | X 方向偏移步长（单位：米，即 1cm） |
| `V_D_Y` | number | 0.01 | Y 方向偏移步长（单位：米，即 1cm） |
| `V_D_offset` | number | - | Vision Master 回传的标定偏移量 |
| `V_B_run` | boolean | false | 标定运行标志 |
| `Realtime_Waypoint` | waypoint | - | 当前实时路点（用于偏移运动） |

#### 5.2 `main.xml` — 程序流程定义

定义自动化九点标定的完整执行序列，所有运动采用 **MoveJoint** 方式。

```
初始拍照位（Move2paizhao）
  → 设置 V_D_X = 0.01, V_D_Y = 0.01
  → 等待 0.5s
  ↓
九宫格遍历（3×3 网格，步长 1cm）：
  TO1 (+X) → send_position1 → Wait → TO2 (+X) → send_position2 → Wait → TO3 (+X) → send_position3 → Wait
  TO4 (+Y) → send_position4 → Wait → TO5 (+X) → send_posion5  → Wait → TO6 (+X) → send_posion6  → Wait
  TO7 (-Y) → send_position7 → Wait → TO8 (-X) → send_position8 → Wait → TO9 (-X) → send_position9 → Wait
  ↓
返回拍照位（Move2paizhao）
```

**九宫格偏移方向示意**：

```
     Y↑
     │  (4)──(5)──(6)
     │   │    │    │
     │  (1)──(2)──(3)
     │   │    │    │
     │  (拍照) (7)──(8)──(9)
     └─────────────────→ X
```

#### 5.3 `main.aubo` — 主程序 Lua 脚本

包含所有 `send_positionX` 函数的定义（block script），每个函数独立处理对应标定点的坐标发送逻辑。主流程依次调用各函数，并在每步之间插入 0.5 秒等待。

---

### 6. `bt/` — 调试回溯文件

- **`backtrace_aubope`**（32 行）：AUBO PE（编程环境）进程的调用栈回溯
- **`backtrace_server`**（23 行）：服务端进程的调用栈回溯

用于故障排查和崩溃分析。

---

### 7. `log/` — 运行日志

| 日志目录 | 内容 |
|---------|------|
| `clientlog/logfiles/` | 机械臂客户端运行日志（`trace_all_aubope.log.*`） |
| `serverlog/logfiles/` | 服务端运行日志（`trace_all_server.log.*`，约 30 个滚动文件） |
| `syslog/log/` | Ubuntu 系统日志（apt、dpkg、lightdm、网络等） |
| `serverdb/` | 服务端数据库相关日志（按时间戳命名的 .db 文件） |

---

## 标定流程概要

```mermaid
graph TB
    A[机械臂移至拍照位] --> B[设置 V_D_X / V_D_Y = 0.01]
    B --> C[按九宫格依次偏移移动]
    C --> D[每个点执行 send_positionX]
    D --> E[TCP 发送 CAL;IDX;X;Y 给 Vision Master]
    E --> F{Vision Master 拍照识别}
    F -->|ok| G[继续下一个点]
    F -->|match_fail| H[终止标定]
    G --> I{9 点完成?}
    I -->|否| C
    I -->|是| J[返回拍照位]
    J --> K[Vision Master 计算标定参数]
    K --> L[通过 run.aubo 下发 run,offset]
    L --> M[机械臂更新 V_D_offset 和 V_B_run]
```

---

## 部署说明

1. 将 `project/` 目录导入 AUBO PE 编程环境
2. 确保机械臂控制器 IP 为 `192.168.35.35`（与 Vision Master 同网段）
3. 在 Vision Master 端配置对应端口的 TCP Server（端口 8000~8010）
4. 先行启动 `run.aubo` 脚本，等待 Vision Master 下发标定结果
5. 运行 `main.xml` / `main.aubo` 执行九点自动标定流程

---

## 相关文件

- 上级目录 [N_pointBiaoDing 分支](..) — 提交信息：`增加与Vision Master配合的九点标定机械臂工程文件`
- [VisionMaster TCP 接口说明](../docs/VisionMaster_TCP接口说明_联调与正式协议_V1.1.md)
