# 具身智能精密装配赛 Agent 系统设计文档

> **项目名称**：Embodied-Intelligence  
> **赛事**：2026年中国大学生机械工程创新创意大赛 · 具身智能精密装配赛  
> **版本**：v1.0  
> **最后更新**：2026-07-20

---

## 目录

1. [项目概述](#1-项目概述)
2. [竞赛规则与要求](#2-竞赛规则与要求)
3. [硬件环境](#3-硬件环境)
4. [网络拓扑与通信协议](#4-网络拓扑与通信协议)
5. [软件环境与技术栈](#5-软件环境与技术栈)
6. [分工边界——我们做什么、官方提供什么](#6-分工边界)
7. [任务一：场景识别——详细设计](#7-任务一场景识别详细设计)
8. [任务二：装配指令——详细设计](#8-任务二装配指令详细设计)
9. [系统架构总览](#9-系统架构总览)
10. [模块接口定义](#10-模块接口定义)
11. [数据格式规范](#11-数据格式规范)
12. [Web GUI 管理界面](#12-web-gui-管理界面)
13. [异常处理矩阵](#13-异常处理矩阵)
14. [配置管理](#14-配置管理)
15. [项目目录结构](#15-项目目录结构)
16. [开发与测试策略](#16-开发与测试策略)

---

## 1. 项目概述

### 1.1 项目目标

开发一套运行在 PC 端的 Python Agent 程序，通过局域网与多个硬件设备（协作机器人、AI 边缘计算平台、工业相机/视觉软件）协同工作，实现**全自动化**的具身智能精密装配任务。

具体而言，Agent 需要完成两项核心任务：

- **任务一（场景识别）**：通过语音唤醒，控制机械臂移动相机拍摄裁判发放的任务卡，将图片上传至云端大模型进行场景解析，最后通过语音播报识别结果。
- **任务二（装配指令）**：通过语音唤醒，拍摄任务卡获取装配指令，由大模型解析后按顺序执行 6 个彩色方块的抓取与放置，全程通过视觉反馈进行闭环控制。

整个评审过程为 **5 分钟**，期间不允许人工干预。

### 1.2 关键约束

| 约束 | 说明 |
|------|------|
| **全自动化** | 赛队说"准备就绪"后，除语音交互外不可做任何操作 |
| **语音唤醒** | 必须使用唤醒词"小具同学"，唤醒后回应"我已就绪，请下达指令" |
| **时间限制** | 调试 30-40 分钟，演示 5 分钟 |
| **网络自备** | 现场不提供网络，大模型 API 需自备热点 |
| **已放置方块不可再移动** | 一旦方块被放到目标托盘上，后续操作不得触碰 |
| **任务卡保密** | 赛队不得提前接触任务卡内容 |
| **文本输入备用** | 仅语音交互失败时可用，需向裁判申请 |

---

## 2. 竞赛规则与要求

### 2.1 装配实训台组成

根据赛题任务书，装配实训台包含以下硬件：

| 设备 | 数量 | 说明 |
|------|------|------|
| 协作机器人 | 1 台 | AUBO 协作机器人，末端搭载电动吸盘，同时挂载工业单目相机 |
| 工业单目相机 | 1 个 | 安装在机器人末端，随机器人运动 |
| 光源 | 1 个 | 通过 DO_00 控制开关 |
| 电动吸盘 | 1 个 | 机器人末端执行器，用于吸取方块 |
| AI 边缘计算平台 | 1 台 | 黑芝麻智能 BST Aura NX-5000-D 开发板（EAI_BOX），集成语音交互系统 |
| 交换机 | 1 台 | 局域网组网设备 |
| 托盘 | 1 个 | 包含 6 个 30mm×30mm 彩色方块（红、橙、黄、绿、蓝、紫），打印在纸上 |
| 物料方块 | 6 个 | 边长 30mm 的塑料正方体，颜色分别为红、橙、黄、绿、蓝、紫，表面平整无凸起 |

### 2.2 评审流程

评审流程分为两个阶段：

**调试阶段（30-40 分钟）**：
- 赛队自备电脑，自行准备机器人程序、大模型智能体程序、语音交互系统和视觉工程文件
- 可通过 U 盘拷贝文件
- 可自带标定工具（如标定板）
- 在此时间内完成大模型部署、语音交互测试、视觉参数校准、任务卡识别调试

**演示阶段（5 分钟）**：
- 裁判随机调整所有方块和托盘的位置
- 裁判随机发放任务卡 1 和任务卡 2
- 赛队说"准备就绪"后，所有程序必须全部运行
- 赛队通过语音唤醒触发任务
- 整个演示过程除展示视觉处理界面、确认语音交互、大模型分析文本外不可做任何操作
- 如任务失败或中断，需重抽任务卡重新开始，取最优成绩

### 2.3 语音交互要求

| 要求 | 说明 |
|------|------|
| 唤醒词 | 统一为 **"小具同学"** |
| 唤醒响应 | 机器人需语音回应 **"我已就绪，请下达指令"** |
| 交互方式 | 优先支持自然语言语音交互 |
| 备用方式 | 文本输入功能，仅作为语音交互失败时的补充，需向裁判申请并获同意 |
| 禁止方式 | 禁止使用按键、触摸屏、串口等非指定方式输入指令 |
| 任务完成 | 每次任务执行完成后语音提示 **"任务已完成"** |
| 全部完成 | 两个任务全部完成后语音播报 **"两个任务均已完成"** |

### 2.4 视觉处理要求

视觉系统需要实现三大核心功能：

1. **任务卡 1、任务卡 2 的内容识别与解析**：拍摄任务卡，上传至大模型进行内容识别
2. **待装配区所有方块的识别**：识别源区中方块的颜色和位置（像素坐标转世界坐标）
3. **装配区托盘的识别**：识别目标托盘上 6 个色块的位置和颜色，判断每个色块是否被方块覆盖

**重要约定**：大模型需对任务卡识别结果进行校验。若识别失败（如任务卡内容模糊、遮挡），需语音提示"任务卡识别失败，请确认任务卡位置"。

### 2.5 装配要求

- 方块必须放置到托盘相应颜色框内（即目标色块上方）
- 方块放置后不得倾倒、滑动，需保持稳定
- 方块放置后不可再次触碰、调整
- 采用强行按压、拖拽等方式导致物料或设备损坏的，扣除全部分数

### 2.6 任务卡说明

- 任务卡 1：包含生活中常见的物体图片，用于场景识别
- 任务卡 2：包含装配指令，格式为自然语言描述，如："先把红色方块放到黄色托盘上，再把绿色方块放到红色托盘上，接着把橙色方块放到蓝色托盘上，然后把蓝色方块放到紫色托盘上，再把黄色方块放到橙色托盘上，最后把紫色方块放到绿色托盘上"
- 任务卡 2 可能给出 4 条指令（而非 6 条），系统需要自动判断指令条数并做好结束机制
- 任务卡由裁判在评审过程中随机抽取，赛队不得提前接触

### 2.7 特别提醒

- 调试过程中如因拷贝或调试程序删除机器人系统文件导致系统崩溃，按 0 分处理
- 机器人初始姿态为 0 姿态
- 正式评审开始前，裁判统一随机调整所有方块、托盘位置
- 任务卡发放后不得触碰任务卡、方块及托盘
- 大模型可使用本地部署的开源模型或云端 API，现场不提供网络
- 电脑环境和大模型运行环境需提前自行搭建
- 光源打开关闭方式为 DO_00
- 调试时间内因自身原因导致设备损伤，时间损失自行承担，调试时间不做暂停与延时
- 任务卡识别过程中，不得通过调整任务卡位置、提示颜色等方式辅助识别

---

## 3. 硬件环境

### 3.1 设备清单及规格

#### 3.1.1 PC 上位机（参赛队自备）

- 操作系统：Windows 10/11 64 位
- 角色：运行 Agent 主控程序、VisionMaster 视觉软件、Web GUI
- IP 地址：`192.168.1.150`（可调整）
- 子网掩码：`255.255.255.0`
- 默认网关：`192.168.1.1`

#### 3.1.2 工业单目相机

- 型号：海康机器人工业相机
- 协议：GigE Vision 或 USB3Vision
- 安装位置：机器人末端，随机器人运动
- IP 地址：`192.168.1.151`（可调整）
- 角色：视觉采集，拍摄任务卡、源区方块、目标托盘

#### 3.1.3 AUBO 协作机器人

- 型号：AUBO 协作机器人
- 末端执行器：电动吸盘
- 通信协议：TCP（基于 Lua AUBOScript）
- 脚本接口：参考《示教器 V4.x 脚本接口手册》
- 坐标系：关节角使用弧度(rad)、距离使用米(m)、时间使用秒(s)、姿态使用四元数
- 初始姿态：0 姿态（比赛开始前）
- IP 地址：`192.168.1.152`（可调整）
- 角色：执行运动指令，移动相机和吸盘

#### 3.1.4 EAI_BOX（AI 边缘计算平台）

- 硬件型号：黑芝麻智能 BST Aura NX-5000-D 开发板
- 处理器：8 核 CPU，150KDMIPS
- AI 算力：70 TOPS NPU
- 内存：16GB LPDDR5
- 存储：64GB UFS 3.1
- 操作系统：Ubuntu
- 双网口：
  - eth0：外网口（固定 IP `192.168.34.200`）
  - eth1：内网口（固定 IP `192.168.35.200`）
- 连接方式：SSH（root/bst2025）、RDP（bst/bst2025）、ADB、串口
- IP 地址：`192.168.1.153`（可调整，比赛现场按实际配置）
- 角色：运行语音服务（唤醒词检测、VAD、录音、ASR、TTS 播报）

#### 3.1.5 交换机

- 角色：将所有设备组成局域网，子网 `192.168.1.0/24`

#### 3.1.6 托盘与物料方块

- 托盘：包含 6 个 30mm×30mm 彩色方块（红、橙、黄、绿、蓝、紫），打印在纸上
- 物料方块：6 个边长 30mm 的塑料正方体，颜色分别为红、橙、黄、绿、蓝、紫
- 方块初始位置：待装配区，具体位置由裁判随机调整，方块排列不整齐，可能存在旋转角度

### 3.2 物理布局示意

```
┌─────────────────────────────────────────────────────────┐
│                      装配实训台                          │
│                                                         │
│   ┌─────────────┐                                       │
│   │   机器人本体  │                                       │
│   │   (AUBO)    │                                       │
│   │             │                                       │
│   │   ┌───────┐ │     ┌──────────────┐                  │
│   │   │ 吸盘   │ │     │   待装配区    │                  │
│   │   │ +相机  │─┼────→│  (6个方块)    │                  │
│   │   └───────┘ │     └──────────────┘                  │
│   └─────────────┘                                       │
│                         ┌──────────────┐                │
│                         │   目标托盘    │                │
│                         │  (6个色块)    │                │
│                         └──────────────┘                │
│                                                         │
│   任务卡1 / 任务卡2（裁判随机发放）                       │
│                                                         │
│   ┌──────────────┐     ┌──────────────┐                 │
│   │   EAI_BOX    │     │  交换机       │                 │
│   │  (语音服务)   │─────│              │                 │
│   └──────────────┘     └──────────────┘                 │
│                              │                          │
│                    ┌─────────┴─────────┐                │
│                    │     PC (自备)      │                │
│                    │  Agent + VM + GUI │                │
│                    └───────────────────┘                │
└─────────────────────────────────────────────────────────┘
```

---

## 4. 网络拓扑与通信协议

### 4.1 网络拓扑图

```
                       交换机 (192.168.1.0/24)
                       子网掩码: 255.255.255.0
                       默认网关: 192.168.1.1
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
   ┌────▼────┐         ┌────▼────┐         ┌────▼────┐
   │   PC    │         │EAI_BOX  │         │ AUBO    │
   │ .150    │         │ .153    │         │ 机器人   │
   │         │         │         │         │ .152    │
   │ Agent   │         │ 语音服务 │         │ Lua脚本  │
   │ VM 视觉 │         │ :8765   │         │ TCP Srv │
   │ Web GUI │         │         │         │         │
   │ :8000   │         │         │         │         │
   └────┬────┘         └─────────┘         └─────────┘
        │
        │ GigE/USB3
        │
   ┌────▼────┐
   │  相机    │
   │ .151    │
   │ VM TCP  │
   │ Server  │
   └─────────┘
```

### 4.2 IP 地址分配表

| 设备 | 默认 IP | 子网掩码 | 默认网关 | 端口 | 通信协议 | 备注 |
|------|---------|----------|----------|------|----------|------|
| PC（Agent） | `192.168.1.150` | 255.255.255.0 | 192.168.1.1 | `:8000` | HTTP（Web GUI） | 可调整 |
| 工业相机 | `192.168.1.151` | 255.255.255.0 | 192.168.1.1 | TCP Server | TCP 字符串/JSON | VisionMaster 绑定 |
| 机器人 | `192.168.1.152` | 255.255.255.0 | 192.168.1.1 | TCP Server | TCP 字符串（Lua） | 端口由官方 Lua 脚本决定 |
| EAI_BOX | `192.168.1.153` | 255.255.255.0 | 192.168.1.1 | `:8765` | HTTP + WebSocket | 语音服务，按官方 IP 调整 |

> **重要说明**：以上 IP 地址为默认配置，比赛现场会根据实际网络环境进行调整。所有 IP 和端口必须在 Web GUI 中可配置，以便现场快速修改。

### 4.3 各通道通信协议详解

#### 4.3.1 PC ↔ EAI_BOX（语音服务）

EAI_BOX 上运行 ARM 语音服务，提供 HTTP REST API 和 WebSocket 事件推送。PC 端 Agent 作为客户端，通过以下端点与语音服务交互：

| 端点 | 方法 | 方向 | 用途 | 说明 |
|------|------|------|------|------|
| `/health` | GET | PC→ARM | 服务状态检查 | 返回 `ready`、`service`、`version`、`provider` |
| `/v1/asr` | POST | PC→ARM | 启动语音识别 | 请求参数含 `mode`、`wakeup_required`、`language` 等 |
| `/v1/tts` | POST | PC→ARM | 文字转语音播报 | 请求参数含 `text`、`backend`、`voice`、`interrupt_policy` |
| `/v1/tts/cancel` | POST | PC→ARM | 打断当前播报 | 用于唤醒时打断正在进行的 TTS 播报 |
| `/v1/events` | WS | ARM→PC | 事件推送 | 长连接，推送 `wakeup.detected`、`asr.final`、`tts.*` 等事件 |

**WebSocket 事件类型**（ARM 主动推送）：

| 事件名 | 触发时机 | 关键字段 |
|--------|----------|----------|
| `wakeup.detected` | 识别到"小具同学"唤醒词 | `session_id`, `wakeup_source`, `timestamp` |
| `asr.partial` | 流式识别中间结果（可选） | `session_id`, `text`, `is_final=false` |
| `asr.final` | 语音识别完成 | `session_id`, `text`, `input_mode`, `record_seconds`, `sample_rate` |
| `asr.failed` | 唤醒、录音、VAD 或识别失败 | `session_id`, `error_code`, `message`, `retryable` |
| `tts.started` | 播报开始 | `session_id`, `text`, `backend`, `voice` |
| `tts.finished` | 播报正常结束 | `session_id`, `text`, `backend`, `voice`, `duration_ms` |
| `tts.cancelled` | 播报被打断 | `session_id`, `text`, `cancel_source` |

**ARM 语音服务的职责边界**（来自官方协议文档）：

- ARM 负责：唤醒词检测、VAD（语音活动检测）、录音、ASR（语音转文字）、TTS（文字转语音播报）、音频资源管理
- ARM 不负责：生成 TaskJSON、控制机器人、写入主证据文件
- PC 主控负责：GUI、Agent 调度、TaskJSON 编排、执行控制、证据汇总

**ARM 语音服务可用性**：根据官方信息，EAI_BOX 桌面有一个一键启动脚本，点击即可启动语音服务。赛后可能需要自行实现本地语音方案（详见 [6.4 语音兼容层](#64-语音兼容层设计)）。

#### 4.3.2 PC ↔ VisionMaster / 相机（视觉）

VisionMaster 4.2.0（海康机器人视觉算法平台）运行在 PC 上，通过 GigE Vision 或 USB3Vision 协议连接工业相机。视觉方案由 VM 图形化界面配置，无需编程。

**通信方式**：

- VM 通过"通信管理"模块配置为 **TCP Server** 模式，监听指定端口（默认 8888，相机 IP `192.168.1.151`）
- PC Agent 作为 **TCP Client** 连接 VM
- Agent 发送**分支切换指令**给 VM，VM 切换到对应的视觉检测方案分支并执行检测
- VM 检测完成后，将结果通过 TCP 发送给 Agent
- VM 拍照的图片保存在 PC 本地指定文件夹中，按时间戳命名（格式：`YYYYMMDDHHmmss.jpeg`）

**VM 分支索引指令表**：

VM 内部配置了 12 个视觉检测方案分支，PC Agent 通过发送分支命令来切换并执行对应的检测方案：

| 命令 | 含义 | VM 分支索引 | 类别 |
|------|------|-------------|------|
| `B_RED` | 红色方块检测 | 1 | 源区方块 |
| `B_ORANGE` | 橙色方块检测 | 2 | 源区方块 |
| `B_YELLOW` | 黄色方块检测 | 3 | 源区方块 |
| `B_GREEN` | 绿色方块检测 | 4 | 源区方块 |
| `B_BLUE` | 蓝色方块检测 | 5 | 源区方块 |
| `B_PURPLE` | 紫色方块检测 | 6 | 源区方块 |
| `T_RED` | 红色托盘色块检测 | 7 | 目标托盘 |
| `T_ORANGE` | 橙色托盘色块检测 | 8 | 目标托盘 |
| `T_YELLOW` | 黄色托盘色块检测 | 9 | 目标托盘 |
| `T_GREEN` | 绿色托盘色块检测 | 10 | 目标托盘 |
| `T_BLUE` | 蓝色托盘色块检测 | 11 | 目标托盘 |
| `T_PURPLE` | 紫色托盘色块检测 | 12 | 目标托盘 |

**VM 模式下的检测流程**：

1. 若要检测源区所有方块：依次发送 `B_RED` → `B_ORANGE` → `B_YELLOW` → `B_GREEN` → `B_BLUE` → `B_PURPLE`
2. 若要检测目标区所有托盘色块：依次发送 `T_RED` → `T_ORANGE` → `T_YELLOW` → `T_GREEN` → `T_BLUE` → `T_PURPLE`
3. 每次发送一个分支命令后，VM 切换到对应方案并执行检测，返回该颜色的检测结果（位置、是否存在等）
4. 如果只需要检测特定颜色（如只关心红色方块），只发送对应的命令即可（如 `B_RED`）

**VM 视觉方案需要配置的功能**（由赛队自行在 VM 中配置）：

1. **任务卡识别方案**（1 个分支）：拍摄任务卡，输出识别文本
2. **源区方块检测方案**（6 个分支，B_RED ~ B_PURPLE）：每个分支检测对应颜色的方块
3. **目标托盘检测方案**（6 个分支，T_RED ~ T_PURPLE）：每个分支检测对应颜色的托盘色块

**VM 模式与 OpenCV 模式的关系**：

- 由于 VisionMaster 4.2.0 为 90 天试用版，且其通信接口的具体格式尚未最终确定
- 系统需要同时支持两种视觉模式：
  - **VM 模式**：通过 TCP 发送分支命令，接收 VM 的检测结果，从文件夹读取 VM 保存的图片
  - **OpenCV 模式**：直接使用 OpenCV 读取图片文件，在 Agent 内部完成所有颜色检测、位置检测
- 两种模式通过配置项切换，共用同一套视觉抽象接口
- 视觉检测逻辑（颜色检测、轮廓检测、托盘占用判断）在 OpenCV 模式下独立实现，与 VM 提供者解耦
- VM 模式下，颜色分类由 VM 方案完成（每个分支专用于一种颜色），Agent 不需要做颜色识别
- OpenCV 模式下，Agent 需要自行实现颜色识别（HSV 阈值）

#### 4.3.3 PC ↔ 机器人（运动控制）

机器人端运行 Lua 脚本（AUBOScript），由官方提供。机器人作为 TCP Server 监听指定端口，PC Agent 作为 TCP Client 连接并发送控制指令。

**通信协议**：基于《示教器 V4.x 脚本接口手册》的 TCP 通信章节。

**数据格式**：逗号分隔的字符串，如 `"posX,posY,posZ,qw,qx,qy,qz"`。

**指令列表**（由官方 Lua 脚本定义，Agent 端对应的发送指令）：

| 指令 | 功能 | 参数格式 | 示例 |
|------|------|----------|------|
| `MOVEJ` | 关节运动到目标位姿 | `MOVEJ,x,y,z,qw,qx,qy,qz` | `MOVEJ,0.1,-0.2,0.5,1.0,0.0,0.0,0.0` |
| `MOVEL` | 直线运动到目标位姿 | `MOVEL,x,y,z,qw,qx,qy,qz` | `MOVEL,0.1,-0.2,0.3,1.0,0.0,0.0,0.0` |
| `GETPOSE` | 获取当前位姿 | `GETPOSE` | 返回 `x,y,z,qw,qx,qy,qz` |
| `STOP` | 紧急停止 | `STOP` | - |
| `SPEED` | 设置末端速度 | `SPEED,0.5` | 设置速度 0.5 m/s |
| `GRIP` | 吸盘吸取 | `GRIP` | - |
| `RELEASE` | 吸盘释放 | `RELEASE` | - |

**坐标系统**：

- 关节角：弧度 (rad)
- 距离：米 (m)
- 时间：秒 (s)
- 姿态：四元数 (qw, qx, qy, qz)
- 关节加速度：rad/s²
- 关节速度：rad/s
- 末端加速度：m/s²
- 末端速度：m/s

**机器人运动的关键位置**：

1. **观察位**：机械臂移动到任务卡上方，使相机对准任务卡进行拍照
2. **多点采样位（3 个）**：机械臂移动到源区/目标区上方的不同角度（正上方、左斜、右斜），用于多点采样减小误差
3. **吸取位**：机械臂移动到目标方块正上方，准备吸取
4. **放置位**：机械臂移动到目标色块正上方，释放方块

**机器人初始状态**：比赛开始前，机器人处于 0 姿态。

---

## 5. 软件环境与技术栈

### 5.1 运行环境

| 项目 | 版本/说明 |
|------|-----------|
| 操作系统 | Windows 10/11 64 位 |
| Python | 3.13 |
| 包管理器 | uv（本项目专用，使用清华镜像源） |
| 虚拟环境 | `.venv/`（自动创建） |
| PyPI 镜像 | `https://pypi.tuna.tsinghua.edu.cn/simple`（仅本项目） |

### 5.2 依赖包清单

| 包名 | 用途 | 备注 |
|------|------|------|
| `numpy` | 数值计算、矩阵运算、坐标变换 | 视觉和机器人运动计算 |
| `opencv-python` | 本地视觉处理 | 颜色检测、轮廓检测、图像读取 |
| `fastapi` | Web 后端框架 | GUI API 服务 |
| `uvicorn` | ASGI 服务器 | 运行 FastAPI 应用 |
| `websockets` | WebSocket 客户端 | 连接 EAI_BOX WS 事件推送 |
| `httpx` | HTTP 客户端 | 调用 EAI_BOX REST API |
| `openai` | 大模型 API 客户端 | 兼容 OpenAI 协议，调用百炼等第三方大模型 |
| `pydantic` | 数据验证 | 配置管理、数据结构定义 |
| `python-dotenv` | 环境变量加载 | 从 `.env` 文件加载配置 |
| `click` | CLI 命令行工具 | Agent 启动命令 |
| `loguru` | 结构化日志 | 时间戳日志输出 |
| `pyinstaller` | 应用打包 | 打包为 Windows exe |
| `pytest` | 单元测试 | 开发测试 |
| `ruff` | 代码检查和格式化 | 开发代码质量 |
| `mypy` | 静态类型检查 | 开发类型安全 |

### 5.3 大模型 API

- 协议：OpenAI 兼容协议（`/v1/chat/completions`）
- 模型：第三方云端多模态大模型（如阿里云百炼 Qwen-VL-Max），同时支持视觉输入和文本输出
- 网络：需自备热点（手机热点），比赛现场不提供网络
- base_url：可配置，兼容不同提供商

### 5.4 VisionMaster 视觉软件

- 软件：VisionMaster V4.2.0 定制试用版
- 试用期限：90 天
- 资料获取：
  - 百度网盘：`https://pan.baidu.com/s/1DJrCENMdkDtCOpN16PidXQ?pwd=aubo`
  - 帮助文档：软件内 F1 帮助手册
  - 教学视频：海康机器人官网 V 学院 `https://www.v-club.com/vCollage`

### 5.5 AUBO 机器人仿真软件

- 软件：AUBOPE 或 ARCS（二选一）
- 运行方式：VMware Workstation Player 虚拟机
- 虚拟机系统：Ubuntu
- 资料获取：
  - PE 虚拟机：`https://pan.baidu.com/s/1aSrQBSZY8Pyvi7WpGlcmZQ?pwd=ce44`
  - ARCS 虚拟机：`https://pan.baidu.com/s/1MIdxl-jTNvdR6b1nOHD4sw?pwd=996s`
  - 教学视频：遨博机器人官网 `https://www.aubo-robotics.cn/videos`

---

## 6. 分工边界——我们做什么、官方提供什么

### 6.1 官方提供（不需要我们实现）

| 组件 | 提供方 | 说明 |
|------|--------|------|
| 机器人 Lua 脚本 | 官方 | 机器人端 TCP Server 通信脚本，接收指令并执行运动控制 |
| 机器人仿真环境 | 官方 | AUBOPE 或 ARCS 虚拟机 |
| ARM 语音服务 | 官方 | EAI_BOX 上一键启动的语音服务，提供唤醒、ASR、TTS |
| VisionMaster 软件 | 官方 | 视觉算法平台，通过图形化配置视觉方案 |
| 机器人硬件 | 官方 | AUBO 协作机器人本体和控制柜 |
| EAI_BOX 硬件 | 官方 | 黑芝麻智能开发板，预装 Ubuntu 和语音服务 |

### 6.2 我们需要实现（PC Agent）

| 模块 | 说明 |
|------|------|
| 语音适配器 | 封装 ARM 语音服务的 HTTP/WS 调用，支持后续替换为本地语音方案 |
| 视觉适配器 | 支持 VM 模式和 OpenCV 模式，实现颜色检测、位置检测、托盘占用判断 |
| 机器人适配器 | TCP 客户端，封装机器人运动指令 |
| 大模型客户端 | OpenAI 协议客户端，支持图片理解和结构化输出 |
| 任务编排器 | 状态机驱动的任务执行引擎，协调所有模块完成比赛流程 |
| Web GUI | 状态监控、日志查看、配置管理、手动控制面板 |
| 日志系统 | JSONL 格式时间戳日志，记录每一步操作 |
| CLI 入口 | 命令行启动工具 |

### 6.3 我们需要在 VM 中配置（视觉方案）

| 方案 | 功能 |
|------|------|
| 任务卡识别方案 | 拍摄任务卡，配置通信管理模块发送结果 |
| 源区方块检测方案 | 拍摄待装配区，识别方块颜色和位置 |
| 目标托盘检测方案 | 拍摄目标托盘，识别色块颜色和位置 |

### 6.4 语音兼容层设计

由于 ARM 语音服务由官方提供一键启动脚本，具体实现细节尚未完全公开，且赛后可能需要自行搭建本地语音方案，语音模块采用**抽象接口 + 多实现**的兼容层设计：

```
SpeechProvider（抽象基类）
    │
    ├── ArmSpeechProvider
    │   └── 通过 HTTP/WS 调用 EAI_BOX 语音服务
    │   └── 当前阶段的主要实现
    │
    ├── LocalSpeechProvider（后续实现）
    │   └── 本地麦克风 + 唤醒词检测 + ASR + TTS
    │   └── 用于 ARM 不可用时的备用方案
    │
    └── TextFallbackProvider（已实现）
        └── 文本输入兜底模式
        └── 用于语音完全不可用时的紧急回退
```

**设计原则**：
- 上层任务编排器只依赖 `SpeechProvider` 抽象接口，不感知底层实现
- 切换语音方案只需修改配置项，不需要修改任务编排逻辑
- 后续实现 `LocalSpeechProvider` 时，只需实现接口方法即可

---

## 7. 任务一：场景识别——详细设计

### 7.1 任务概述

任务一的目标是：裁判发放任务卡 1 后，赛队通过语音唤醒触发任务。机器人移动相机对准任务卡拍照，将图片上传至大模型进行场景解析，最后通过语音播报识别结果。

### 7.2 前置条件

- Agent 已启动，处于 IDLE 状态
- 所有设备已连接（机器人、EAI_BOX、相机）
- 裁判已发放任务卡 1
- 任务卡 1 放置在指定位置

### 7.3 详细步骤

#### Step 1：语音唤醒与指令接收

1. 用户说出唤醒词 **"小具同学"**
2. EAI_BOX 检测到唤醒词，通过 WebSocket 推送 `wakeup.detected` 事件
3. Agent 收到事件后：
   - 状态转换：`IDLE → WAITING`
   - 调用 TTS 播报：**"我已就绪，请下达指令"**
   - 调用 ASR 启动语音识别
4. 用户说出任务触发指令（如"启动场景识别"、"场景识别"、"启动任务一"等，支持模糊匹配）
5. EAI_BOX 通过 WebSocket 推送 `asr.final` 事件，包含识别文本
6. Agent 收到文本后：
   - 匹配是否包含任务一触发关键词
   - 匹配成功 → 状态转换：`WAITING → EXECUTING_TASK1`
   - 匹配失败 → 保持 WAITING 状态，等待用户重新说出指令

#### Step 2：机械臂移动至观察位

1. Agent 通过 RobotAdapter 发送关节运动指令，将机械臂从当前位置移动到观察位
2. 观察位是预先示教好的位置，使相机能够清晰拍摄任务卡
3. 运动过程中记录日志：`robot_move` 事件，包含目标位姿
4. 运动完成后等待 0.5 秒，确保机械臂稳定

#### Step 3：拍照获取任务卡图像

1. Agent 通过 VisionAdapter 触发拍照：
   - VM 模式：发送任务卡分支指令，VM 执行任务卡识别方案
   - OpenCV 模式：直接调用相机拍照
2. 图片保存到指定文件夹，文件名格式：`YYYYMMDDHHmmss.jpeg`
3. Agent 从文件夹读取最新图片（按时间戳排序）
4. 记录日志：`vision_capture` 事件，包含图片路径

#### Step 4：大模型场景解析

1. Agent 将图片上传至大模型，附带以下提示词：

```
请识别图片中的物体，按以下 JSON 格式严格返回，不要添加任何其他内容：
{
  "scene": "场景名称（如：厨房、办公室、户外等）",
  "objects": ["物体1", "物体2", "物体3"],
  "description": "一句完整的中文场景描述，适合语音播报"
}
```

2. 大模型返回 JSON 字符串
3. Agent 解析 JSON，提取 `scene`、`objects`、`description`
4. 如果 JSON 解析失败（大模型返回格式不正确），重试一次
5. 如果重试仍失败，使用原始文本作为播报内容
6. 记录日志：`ai_response` 事件，包含模型名称、Token 消耗、返回内容

#### Step 5：语音播报结果

1. Agent 将 `description` 字段作为 TTS 播报文本
2. 调用 TTS 播报：`"场景识别完成。{description}"`
3. 等待播报完成（监听 `tts.finished` 事件）

#### Step 6：任务完成

1. 状态转换：`EXECUTING_TASK1 → DONE`（如果任务二也已完成）或回到 `IDLE`（等待任务二）
2. 语音播报：**"任务已完成"**
3. 记录日志：`task_done` 事件

### 7.4 异常处理

| 异常场景 | 处理方式 |
|----------|----------|
| 唤醒超时 | 保持 IDLE 状态，等待用户再次唤醒 |
| ASR 识别失败（`asr.failed`） | 播报"请重新说出指令"，保持 WAITING 状态 |
| ASR 返回的文本不匹配任何任务触发词 | 播报"未识别的指令，请重新说出"，保持 WAITING 状态 |
| 机器人运动失败 | 立即停止（STOP），播报"机器人运动异常"，状态转 ERROR，等待唤醒重试 |
| 拍照失败 | 重试拍照 3 次，仍失败则播报"拍照失败，请检查相机"，状态转 ERROR |
| 大模型 API 调用失败 | 重试 3 次，仍失败则播报"大模型调用失败"，状态转 ERROR |
| 大模型返回格式异常 | 重试 1 次，仍失败则使用原始文本播报 |
| 任务卡识别失败（大模型判断内容模糊） | 播报"任务卡识别失败，请确认任务卡位置"，状态转 ERROR |

### 7.5 任务一状态流转图

```
IDLE ──(wakeup.detected)──► WAITING
                               │
                    (ASR: 任务一触发词)
                               │
                               ▼
                        EXECUTING_TASK1
                               │
                    ┌──────────┼──────────┐
                    │          │          │
                    ▼          ▼          ▼
                 Step 2     Step 3     Step 4-6
                (移动)     (拍照)    (AI+播报)
                    │          │          │
                    └──────────┴──────────┘
                               │
                          (任务完成)
                               │
                               ▼
                     DONE / IDLE (等待任务二)
```

---

## 8. 任务二：装配指令——详细设计

### 8.1 任务概述

任务二的目标是：裁判发放任务卡 2 后，赛队通过语音唤醒触发任务。机器人拍摄任务卡获取装配指令，由大模型解析指令链，然后按顺序执行 6 个（或 4 个）彩色方块的抓取与放置。整个过程通过多点视觉采样、防扰动检测、颜色识别回退等机制确保装配的准确性和鲁棒性。

### 8.2 前置条件

- Agent 已启动
- 所有设备已连接
- 裁判已发放任务卡 2
- 裁判已随机调整所有方块和托盘的位置
- 任务一可能已完成，也可能尚未执行（任务一和任务二无先后顺序）

### 8.3 详细步骤

#### Step 1：语音唤醒与指令接收

与任务一的 Step 1 相同，但触发词匹配任务二关键词（如"启动任务二"、"开始装配"、"装配指令"、"启动装配"等）。

ASR 识别到指令后，状态转换：`WAITING → EXECUTING_TASK2`。

#### Step 2：拍摄任务卡 2 并解析装配指令

##### 2.1 拍照任务卡

1. 机械臂移动至观察位（对准任务卡 2）
2. 触发拍照，获取任务卡 2 图片
3. 从文件夹读取图片

##### 2.2 大模型解析指令

上传图片至大模型，附带以下提示词：

```
请识别图片中的装配指令文本，按以下 JSON 格式严格返回，不要添加任何其他内容：

{
  "tasks": [
    {"seq": 1, "block_color": "红", "target_color": "黄"},
    {"seq": 2, "block_color": "绿", "target_color": "红"}
  ],
  "total_detected": 4,
  "has_more": false,
  "note": ""
}

规则：
1. 颜色仅限：红、橙、黄、绿、蓝、紫
2. seq 从 1 开始递增
3. total_detected 为实际识别到的指令条数（可能为 4 条或 6 条）
4. has_more 为 false（表示指令到此结束）
5. 如果指令不足 6 条，在 note 中说明
6. 指令格式如："先把红色方块放到黄色托盘上，再把绿色方块放到红色托盘上..."
```

##### 2.3 解析结果校验

1. 解析大模型返回的 JSON
2. 校验逻辑：
   - `tasks` 数组非空，至少 1 条指令
   - 每条指令的 `block_color` 和 `target_color` 都在 6 种颜色范围内
   - `block_color` 不能等于 `target_color`（不能把方块放到同色位置）
   - `seq` 连续递增
3. 如果校验失败，重试一次大模型解析
4. 如果重试仍失败，播报"指令解析失败，请确认任务卡"，状态转 ERROR
5. 记录日志：`ai_response` 事件，包含完整的指令链

##### 2.4 结束机制

- 大模型返回 `total_detected` 表示实际指令条数
- 如果 `total_detected == 4`，则只执行 4 条指令，剩余 2 个方块不移动
- 如果 `total_detected == 6`，则执行全部 6 条指令
- 每条指令执行完成后，检查是否还有下一条指令，没有则任务完成

#### Step 3：初始多点采样建图

在开始装配之前，需要进行多点采样，建立源区和目标区的坐标映射。

##### 3.1 采样策略

机械臂移动到 **3 个不同的拍摄位置**，分别拍摄源区和目标区：

| 采样位 | 说明 | 拍摄内容 |
|--------|------|----------|
| 位置 1 | 正上方 | 源区所有方块 + 目标区所有色块 |
| 位置 2 | 左斜 15°~20° | 源区所有方块 + 目标区所有色块 |
| 位置 3 | 右斜 15°~20° | 源区所有方块 + 目标区所有色块 |

##### 3.2 源区采样

每个位置：
1. 机械臂移动到采样位
2. 拍照源区（只拍源区，不与目标区混合）
3. 识别所有方块：颜色 + 像素坐标 + 旋转角度
4. 记录结果

3 个位置采样完成后：
1. 对同一颜色的方块，取 3 次位置的平均值作为最终坐标
2. 如果某个角度识别不到某个方块（可能被遮挡），使用其他角度的结果
3. 构建源区映射表：`{颜色: (avg_x, avg_y, angle)}`

##### 3.3 目标区采样

每个位置：
1. 机械臂移动到采样位
2. 拍照目标区（只拍目标区，不与源区混合）
3. 识别所有色块：颜色 + 像素坐标
4. 记录结果

3 个位置采样完成后：
1. 对同一颜色的色块，取 3 次位置的平均值
2. 构建目标区基准映射表：`{颜色: (avg_x, avg_y)}`
3. 此时所有色块应该都是空闲的（初始状态），记录为基准

##### 3.4 坐标转换

- 像素坐标 → 世界坐标（机器人坐标系）
- 需要手眼标定参数（相机内参、外参）
- 补偿参数集中在 `calibrator.py` 中，方便现场调整

#### Step 4：逐条执行装配指令

对指令链中的每一条指令（如 `{seq: 1, block_color: "红", target_color: "黄"}`），执行以下子步骤：

##### 4a. 拍照源区 → 定位目标方块

1. 机械臂移动到源区采样位（正上方）
2. 拍照源区
3. 识别所有方块的颜色和位置
4. 在结果中查找 `block_color` 对应的方块：
   - **找到** → 记录其像素坐标 → 继续
   - **找不到** → TTS 播报 `"{block_color}颜色方块缺失，跳过"`，跳到下一条指令
5. 记录日志：`block_located` 事件，包含颜色和位置

##### 4b. 拍照目标区 → 检查目标色块空闲

1. 机械臂移动到目标区采样位（正上方）
2. 拍照目标区
3. 对 `target_color` 对应的色块位置，检查是否被方块覆盖：
   - 计算覆盖率：检测到的方块面积 / 色块面积
   - **覆盖率 > 70%** → 色块已被占用 → TTS 播报 `"{target_color}位置已占用，跳过"`，跳到下一条指令
   - **覆盖率 < 30%** → 色块空闲 → 继续
   - **覆盖率 30%-70%** → 不确定状态 → 再次拍照确认 → 第二次仍不确定则按"已占用"处理
4. 记录日志：`tray_check` 事件，包含色块颜色和占用状态

**覆盖率计算说明**：
- 托盘上的色块是 30mm×30mm 的打印色块，方块也是 30mm×30mm
- 方块放置后可能不完全覆盖色块（存在误差），需要设置阈值
- 70% 的阈值允许一定程度的放置偏差，同时避免误判
- 在实际测试中可能需要调整此阈值

##### 4c. 防扰动检查

在执行抓取之前，需要确认方块是否被外部扰动（如被人移动）。

1. 在同一位置再次拍照源区
2. 对比当前方块位置与 4a 中记录的位置：
   - 位置偏差 < 阈值（如 5mm）→ 方块未被移动 → 继续
   - 位置偏差 ≥ 阈值 → 方块被移动 → 重新拍照定位源区所有方块 → 更新位置
3. 记录日志：`stability_check` 事件

**防扰动检查的必要性**：比赛现场可能有人经过或意外触碰导致方块位置变化，此检查确保每次抓取前目标方块的位置是最新的。

##### 4d. 吸取方块

1. 将像素坐标转换为世界坐标（机器人坐标系）
2. 计算机械臂目标位姿（吸盘对准方块中心，从上方垂直接近）
3. 发送 `MOVEL` 指令移动至方块上方（安全高度，如方块上方 50mm）
4. 发送 `MOVEL` 指令缓慢下降至吸取高度
5. 发送 `GRIP` 指令启动吸盘
6. 发送 `MOVEL` 指令抬升至安全高度
7. 记录日志：`block_gripped` 事件

##### 4e. 放置方块

1. 将目标色块的像素坐标转换为世界坐标
2. 计算机械臂目标位姿（吸盘对准色块中心，从上方垂直接近）
3. 发送 `MOVEL` 指令移动至目标色块上方（安全高度）
4. 发送 `MOVEL` 指令缓慢下降至放置高度
5. 发送 `RELEASE` 指令释放吸盘
6. 发送 `MOVEL` 指令抬升至安全高度
7. 记录日志：`block_placed` 事件

##### 4f. 放置确认

1. 拍照目标区
2. 检查目标色块的覆盖率：
   - **覆盖率 > 70%** → 放置成功 → 继续下一条指令
   - **覆盖率 < 70%** → 放置可能失败 → 进入微调重放逻辑
3. 微调重放：
   - 重新拍照定位目标色块中心
   - 微调放置位置（偏移量基于上次偏差计算）
   - 重新放置
   - 最多重试 3 次
   - 3 次后覆盖率仍不足 → TTS 播报 `"{block_color}方块放置异常，跳过"`，继续下一条指令
4. 记录日志：`placement_confirm` 事件，包含覆盖率

##### 4g. 已放置方块保护

- 一旦方块被放置到目标色块上且覆盖率检查通过，该方块被视为"已放置"
- 后续操作不得触碰已放置的方块
- 如果后续指令要求移动已放置方块的颜色，在 4a 中会找不到（因为源区已无该颜色方块），自动跳过

##### 4h. 源区重复颜色问题

在任务执行过程中，可能出现以下情况：
- 红方块已放到黄托盘上
- 下一条指令是"把绿方块放到红托盘上"
- 此时源区有绿方块，目标区的红托盘空闲

**不会出现"两个相同颜色"的混淆问题**，因为：
- 源区只拍待装配区，识别的是"还未被移动的方块"
- 目标区只拍托盘，识别的是"色块是否被覆盖"
- 两个区域分开拍摄，不会混淆

但是，如果指令中出现以下情况（如"把红方块放到黄托盘"后接着"把红色方块放到蓝托盘"）：
- 第一条指令已把红方块移走，源区已无红方块
- 第二条指令的 4a 步骤会找不到红方块 → 自动跳过

#### Step 5：任务完成

1. 所有指令执行完毕（或所有未跳过的指令都已完成）
2. 状态转换：`EXECUTING_TASK2 → DONE`
3. 语音播报：**"任务已完成"**
4. 如果两个任务都已完成，语音播报：**"两个任务均已完成"**
5. 记录日志：`task_done` 事件

### 8.4 任务二异常处理

| 异常场景 | 处理方式 |
|----------|----------|
| 大模型指令解析失败 | 重试 1 次，仍失败 → 播报"指令解析失败，请确认任务卡" → 状态转 ERROR |
| 指令链校验失败（颜色不在范围内） | 跳过异常指令，播报"第 X 条指令格式异常，跳过" |
| 指令条数不足 6 条 | 正常执行指定条数，完成后播报"任务已完成" |
| 某颜色方块未找到 | 播报"{color}颜色方块缺失，跳过" → 继续下一条 |
| 某颜色方块识别失败（颜色不确定） | 播报"{color}颜色识别失败，跳过" → 继续下一条 |
| 目标色块已被占用 | 播报"{color}位置已占用，跳过" → 继续下一条 |
| 方块被扰动（位置变化） | 重新拍照定位，更新位置 |
| 吸取失败 | 重试吸取 3 次，仍失败 → 播报"吸取失败，跳过" → 继续下一条 |
| 放置覆盖率不足 | 微调重放 3 次，仍失败 → 播报"放置异常，跳过" → 继续下一条 |
| 机器人运动异常 | 立即 STOP，播报"机器人运动异常" → 状态转 ERROR |
| 多点采样时某个角度无法识别 | 使用其他角度的结果，取可用结果的平均值 |

### 8.5 任务二状态流转图

```
IDLE ──(wakeup.detected)──► WAITING
                               │
                    (ASR: 任务二触发词)
                               │
                               ▼
                        EXECUTING_TASK2
                               │
                    ┌──────────┼──────────┐
                    │          │          │
                    ▼          ▼          ▼
                 Step 2     Step 3     Step 4
                (指令解析)  (多点采样)  (逐条装配)
                    │          │          │
                    │          │    ┌─────┴─────┐
                    │          │    │ 4a-4h 循环 │
                    │          │    │ 每条指令   │
                    │          │    └─────┬─────┘
                    │          │          │
                    └──────────┴──────────┘
                               │
                          (全部完成)
                               │
                               ▼
                            DONE
```

---

## 9. 系统架构总览

### 9.1 架构图

```
┌──────────────────────────────────────────────────────────────────┐
│                     PC Agent (192.168.1.150)                      │
│                                                                  │
│  ┌────────────────────────────────────────────────────────────┐  │
│  │                    Web GUI (:8000)                          │  │
│  │  FastAPI + 嵌入式 HTML 仪表盘                                 │  │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌───────────────┐ │  │
│  │  │ 状态监控  │ │ 日志查看  │ │ 配置管理  │ │ 手动控制面板  │ │  │
│  │  └──────────┘ └──────────┘ └──────────┘ └───────────────┘ │  │
│  └──────────────────────────┬─────────────────────────────────┘  │
│                             │ API 调用                            │
│  ┌──────────────────────────▼─────────────────────────────────┐  │
│  │                  TaskOrchestrator                            │  │
│  │  ┌──────────────────────────────────────────────────────┐  │  │
│  │  │                   状态机                               │  │  │
│  │  │  IDLE ◄──► WAITING ◄──► EXECUTING_TASK1/TASK2        │  │  │
│  │  │    ▲                        │              │          │  │  │
│  │  │    │         ERROR ◄────────┘              │          │  │  │
│  │  │    └────────────────────────────────────────┘          │  │  │
│  │  │                              DONE                       │  │  │
│  │  └──────────────────────────────────────────────────────┘  │  │
│  │  ┌──────────────────────────────────────────────────────┐  │  │
│  │  │                  Logger (JSONL)                        │  │  │
│  │  │  每步操作记录时间戳 + 事件类型 + 详细信息                 │  │  │
│  │  └──────────────────────────────────────────────────────┘  │  │
│  └──┬──────────────┬──────────────┬──────────────┬────────────┘  │
│     │              │              │              │                │
│  ┌──▼──────┐ ┌─────▼──────┐ ┌────▼─────┐ ┌─────▼──────┐         │
│  │ Speech  │ │  Vision    │ │  Robot   │ │    AI      │         │
│  │ Adapter │ │  Adapter   │ │  Adapter │ │  Client    │         │
│  │         │ │            │ │          │ │            │         │
│  │ - Arm   │ │ - VM模式   │ │ - TCP    │ │ - OpenAI   │         │
│  │ - Local │ │ - OpenCV   │ │ - 运动   │ │   协议     │         │
│  │ - Text  │ │ - 双模式   │ │ - 吸盘   │ │ - 图片理解 │         │
│  └──┬──────┘ └─────┬──────┘ └────┬─────┘ └─────┬──────┘         │
│     │              │              │              │                │
│  ┌──▼──────────────▼──────────────▼──────────────▼──────────┐   │
│  │                     Config Manager                         │   │
│  │  pydantic Settings + .env + GUI 配置面板                    │   │
│  └───────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────┘
     │              │              │              │
     │ HTTP/WS      │ TCP          │ TCP          │ HTTPS
     │ :8765        │ :151         │ :152         │
     ▼              ▼              ▼              ▼
┌─────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐
│ EAI_BOX │  │VisionMaster│ │  AUBO    │  │ 云端大模型 │
│ 语音服务 │  │  视觉软件  │  │  机器人   │  │(百炼等)   │
│ :8765   │  │  :151     │  │  :152   │  │          │
└─────────┘  └──────────┘  └──────────┘  └──────────┘
```

### 9.2 设计原则

1. **模块隔离**：每个适配器独立封装，模块间通过抽象接口通信，不直接依赖具体实现
2. **配置驱动**：所有 IP、端口、阈值、模式通过配置管理，支持运行时修改
3. **状态机驱动**：任务流程由状态机控制，状态转换清晰，出错可回退
4. **日志完备**：每一步操作都有时间戳记录，便于调试和证据保存
5. **视觉区域分离**：拍照时要么拍源区，要么拍目标区，CV 逻辑可复用，避免混淆
6. **CV 逻辑独立**：检测器（颜色、轮廓、托盘）独立封装，方便单独修改参数和补偿值
7. **语音兼容**：支持 ARM、本地、文本三种语音方案，通过配置切换

---

## 10. 模块接口定义

### 10.1 SpeechProvider（语音提供者抽象接口）

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, Callable
from enum import Enum

class WakeupEvent:
    """唤醒事件"""
    session_id: str
    timestamp: str          # ISO 8601
    wakeup_source: str      # "azure_keyword" 等

class ASRResult:
    """语音识别结果"""
    session_id: str
    text: str               # 识别文本
    input_mode: str         # "live_capture" | "text_override"
    record_seconds: float
    sample_rate: int
    is_final: bool = True

class TTSResult:
    """语音合成结果"""
    text: str
    spoken_text: str
    tts_source: str
    tts_backend: str
    tts_voice: str
    duration_ms: float = 0

class SpeechProvider(ABC):
    """语音提供者抽象接口"""

    @abstractmethod
    async def connect(self) -> bool:
        """建立连接，返回是否成功"""
        ...

    @abstractmethod
    async def disconnect(self):
        """断开连接"""
        ...

    @abstractmethod
    async def health_check(self) -> dict:
        """健康检查，返回服务状态"""
        ...

    @abstractmethod
    async def start_asr(self, timeout_s: float = 10.0) -> ASRResult:
        """启动语音识别，返回识别结果"""
        ...

    @abstractmethod
    async def speak(self, text: str) -> TTSResult:
        """文字转语音播报，返回播报结果"""
        ...

    @abstractmethod
    async def cancel_speak(self):
        """打断当前播报"""
        ...

    @abstractmethod
    def on_wakeup(self, callback: Callable[[WakeupEvent], None]):
        """注册唤醒回调"""
        ...

    @abstractmethod
    def on_asr_result(self, callback: Callable[[ASRResult], None]):
        """注册 ASR 结果回调"""
        ...

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """是否已连接"""
        ...
```

### 10.2 VisionProvider（视觉提供者抽象接口）

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

@dataclass
class BlockInfo:
    """方块信息"""
    color: str              # 颜色：红/橙/黄/绿/蓝/紫
    center_x: float         # 像素坐标 X
    center_y: float         # 像素坐标 Y
    angle: float = 0.0      # 旋转角度
    confidence: float = 0.0 # 识别置信度
    width: float = 0.0      # 轮廓宽度
    height: float = 0.0     # 轮廓高度

@dataclass
class TraySlotInfo:
    """托盘色块信息"""
    color: str              # 色块颜色
    center_x: float         # 像素坐标 X
    center_y: float         # 像素坐标 Y
    occupied: bool          # 是否被方块覆盖
    coverage: float = 0.0   # 覆盖率 (0.0 - 1.0)

@dataclass
class CardResult:
    """任务卡识别结果"""
    image_path: str         # 图片路径
    raw_text: str = ""      # VM 返回的原始文本（VM 模式）
    success: bool = False

@dataclass
class BlocksResult:
    """源区方块检测结果"""
    image_path: str
    blocks: list[BlockInfo]
    timestamp: str

@dataclass
class TrayResult:
    """目标区托盘检测结果"""
    image_path: str
    slots: list[TraySlotInfo]
    timestamp: str

class VisionProvider(ABC):
    """视觉提供者抽象接口"""

    # VM 分支指令常量
    BLOCK_COMMANDS = {
        "红": "B_RED", "橙": "B_ORANGE", "黄": "B_YELLOW",
        "绿": "B_GREEN", "蓝": "B_BLUE", "紫": "B_PURPLE"
    }
    TRAY_COMMANDS = {
        "红": "T_RED", "橙": "T_ORANGE", "黄": "T_YELLOW",
        "绿": "T_GREEN", "蓝": "T_BLUE", "紫": "T_PURPLE"
    }

    @abstractmethod
    async def connect(self) -> bool:
        """建立连接"""
        ...

    @abstractmethod
    async def disconnect(self):
        """断开连接"""
        ...

    @abstractmethod
    async def capture_card(self) -> CardResult:
        """拍照任务卡"""
        ...

    @abstractmethod
    async def detect_block(self, color: str) -> Optional[BlockInfo]:
        """检测指定颜色的方块（VM: 发送对应 B_xxx 分支指令）"""
        ...

    @abstractmethod
    async def detect_all_blocks(self) -> BlocksResult:
        """检测所有方块（VM: 依次发送 B_RED ~ B_PURPLE）"""
        ...

    @abstractmethod
    async def detect_tray_slot(self, color: str) -> Optional[TraySlotInfo]:
        """检测指定颜色的托盘色块（VM: 发送对应 T_xxx 分支指令）"""
        ...

    @abstractmethod
    async def detect_all_tray_slots(self) -> TrayResult:
        """检测所有托盘色块（VM: 依次发送 T_RED ~ T_PURPLE）"""
        ...

    @abstractmethod
    async def trigger_capture(self) -> str:
        """触发拍照，返回图片路径"""
        ...
```

### 10.3 RobotAdapter（机器人适配器接口）

```python
from abc import ABC, abstractmethod
from dataclasses import dataclass

@dataclass
class RobotPose:
    """机器人位姿"""
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    qw: float = 1.0
    qx: float = 0.0
    qy: float = 0.0
    qz: float = 0.0

    def to_command_string(self) -> str:
        """转为机器人指令格式"""
        return f"{self.x},{self.y},{self.z},{self.qw},{self.qx},{self.qy},{self.qz}"

class RobotAdapter(ABC):
    """机器人适配器抽象接口"""

    @abstractmethod
    async def connect(self) -> bool:
        """连接机器人"""
        ...

    @abstractmethod
    async def disconnect(self):
        """断开连接"""
        ...

    @abstractmethod
    async def move_joint(self, pose: RobotPose) -> bool:
        """关节运动到目标位姿"""
        ...

    @abstractmethod
    async def move_line(self, pose: RobotPose) -> bool:
        """直线运动到目标位姿"""
        ...

    @abstractmethod
    async def stop(self) -> bool:
        """紧急停止"""
        ...

    @abstractmethod
    async def get_pose(self) -> RobotPose:
        """获取当前位姿"""
        ...

    @abstractmethod
    async def set_speed(self, speed: float) -> bool:
        """设置末端速度 (m/s)"""
        ...

    @abstractmethod
    async def grip(self) -> bool:
        """吸盘吸取"""
        ...

    @abstractmethod
    async def release(self) -> bool:
        """吸盘释放"""
        ...

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """是否已连接"""
        ...
```

### 10.4 AIClient（大模型客户端接口）

```python
from abc import ABC, abstractmethod
from typing import Optional
from pathlib import Path

class AIClient(ABC):
    """大模型客户端抽象接口"""

    @abstractmethod
    async def analyze_image(
        self,
        image_path: str | Path,
        prompt: str,
        response_format: str = "json"
    ) -> dict:
        """分析图片并返回结构化结果"""
        ...

    @abstractmethod
    async def chat(
        self,
        message: str,
        context: Optional[dict] = None
    ) -> str:
        """文本对话"""
        ...
```

### 10.5 TaskOrchestrator（任务编排器）

```python
from enum import Enum
from typing import Optional

class AgentState(Enum):
    IDLE = "idle"                       # 等待唤醒
    WAITING = "waiting"                 # 已唤醒，等待指令
    EXECUTING_TASK1 = "executing_task1" # 执行任务一
    EXECUTING_TASK2 = "executing_task2" # 执行任务二
    ERROR = "error"                     # 错误状态
    DONE = "done"                       # 所有任务完成

class TaskOrchestrator:
    """任务编排器——状态机驱动的核心调度器"""

    def __init__(
        self,
        speech: SpeechProvider,
        vision: VisionProvider,
        robot: RobotAdapter,
        ai: AIClient
    ):
        ...

    async def start(self):
        """启动 Agent，进入 IDLE 状态"""
        ...

    async def stop(self):
        """停止 Agent"""
        ...

    @property
    def state(self) -> AgentState:
        """当前状态"""
        ...

    @property
    def task1_done(self) -> bool:
        """任务一是否完成"""
        ...

    @property
    def task2_done(self) -> bool:
        """任务二是否完成"""
        ...
```

---

## 11. 数据格式规范

### 11.1 VisionMaster 通信数据格式

#### 11.1.1 分支切换指令（PC → VM）

PC Agent 发送分支命令给 VM，VM 切换到对应的检测方案分支并执行检测：

```
B_RED\n     → 切换到分支 1，检测红色方块
B_BLUE\n    → 切换到分支 5，检测蓝色方块
T_RED\n     → 切换到分支 7，检测红色托盘色块
T_GREEN\n   → 切换到分支 10，检测绿色托盘色块
```

**完整指令列表**：

| 类别 | 指令 | 分支索引 |
|------|------|----------|
| 源区方块 | `B_RED`, `B_ORANGE`, `B_YELLOW`, `B_GREEN`, `B_BLUE`, `B_PURPLE` | 1-6 |
| 目标托盘 | `T_RED`, `T_ORANGE`, `T_YELLOW`, `T_GREEN`, `T_BLUE`, `T_PURPLE` | 7-12 |

#### 11.1.2 VM 返回结果（VM → PC）

VM 执行完分支检测后，将结果通过 TCP 发送给 Agent。检测结果格式待 VM 方案配置完成后确定，至少包含：

- 是否检测到目标颜色
- 检测到的位置坐标（像素坐标）
- 置信度（可选）

> **注意**：以上 VM 通信格式为当前设计。由于 VM 方案的具体配置尚未最终确定，实际格式可能根据现场 VM 配置调整。OpenCV 模式下直接使用本地视觉检测，不依赖 VM 输出。

### 11.2 图片文件命名规范

- 格式：`YYYYMMDDHHmmss.jpeg`
- 示例：`20260720143005.jpeg`
- 存储路径：可配置（默认 `./data/images/`）
- 读取方式：按文件名时间戳排序，读取最新文件
- 路径处理：使用 Windows 原生路径格式（`pathlib.Path`），兼容 VM 的路径格式

### 11.3 大模型输入输出格式

#### 任务一：场景识别

**输入（图片 + 提示词）：**
```
请识别图片中的物体，按以下 JSON 格式严格返回，不要添加任何其他内容：
{
  "scene": "场景名称（如：厨房、办公室、户外等）",
  "objects": ["物体1", "物体2", "物体3"],
  "description": "一句完整的中文场景描述，适合语音播报"
}
```

**期望输出：**
```json
{
  "scene": "厨房",
  "objects": ["苹果", "杯子", "盘子"],
  "description": "场景中包含一个红色苹果、一个白色杯子和一个蓝色盘子"
}
```

#### 任务二：装配指令解析

**输入（图片 + 提示词）：**
```
请识别图片中的装配指令文本，按以下 JSON 格式严格返回，不要添加任何其他内容：

{
  "tasks": [
    {"seq": 1, "block_color": "红", "target_color": "黄"},
    {"seq": 2, "block_color": "绿", "target_color": "红"}
  ],
  "total_detected": 4,
  "has_more": false,
  "note": ""
}

规则：
1. 颜色仅限：红、橙、黄、绿、蓝、紫
2. seq 从 1 开始递增
3. total_detected 为实际识别到的指令条数（可能为 4 条或 6 条）
4. has_more 为 false（表示指令到此结束）
5. 如果指令不足 6 条，在 note 中说明
```

**期望输出（4 条指令）：**
```json
{
  "tasks": [
    {"seq": 1, "block_color": "红", "target_color": "黄"},
    {"seq": 2, "block_color": "绿", "target_color": "红"},
    {"seq": 3, "block_color": "蓝", "target_color": "紫"},
    {"seq": 4, "block_color": "黄", "target_color": "橙"}
  ],
  "total_detected": 4,
  "has_more": false,
  "note": "指令仅包含 4 条，剩余 2 个方块无需移动"
}
```

**期望输出（6 条指令）：**
```json
{
  "tasks": [
    {"seq": 1, "block_color": "红", "target_color": "黄"},
    {"seq": 2, "block_color": "绿", "target_color": "红"},
    {"seq": 3, "block_color": "橙", "target_color": "蓝"},
    {"seq": 4, "block_color": "蓝", "target_color": "紫"},
    {"seq": 5, "block_color": "黄", "target_color": "橙"},
    {"seq": 6, "block_color": "紫", "target_color": "绿"}
  ],
  "total_detected": 6,
  "has_more": false,
  "note": ""
}
```

### 11.4 时间戳日志格式 (JSONL)

每行一个 JSON 对象，包含以下字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `time` | string | ISO 8601 时间戳，精确到毫秒 |
| `event` | string | 事件类型（见下表） |
| 其他字段 | any | 事件相关的详细数据 |

**事件类型定义：**

| 事件名 | 说明 | 额外字段 |
|--------|------|----------|
| `agent_start` | Agent 启动 | `version`, `config` |
| `agent_stop` | Agent 停止 | `reason` |
| `wakeup` | 唤醒词检测 | `source`, `session_id` |
| `asr_result` | 语音识别结果 | `text`, `input_mode`, `confidence` |
| `asr_failed` | 语音识别失败 | `error_code`, `message` |
| `tts_speak` | 语音播报 | `text`, `backend` |
| `tts_done` | 播报完成 | `duration_ms` |
| `task_start` | 任务开始 | `task`, `attempt` |
| `task_done` | 任务完成 | `task`, `duration_s` |
| `task_error` | 任务出错 | `task`, `error`, `message` |
| `robot_connect` | 机器人连接 | `ip`, `port` |
| `robot_move` | 机器人运动 | `target`, `pose`, `type` |
| `robot_stop` | 机器人停止 | `reason` |
| `vision_connect` | 视觉连接 | `mode`, `ip`, `port` |
| `vision_capture` | 视觉拍照 | `type`, `image_path` |
| `vision_detect` | 视觉检测 | `type`, `result` |
| `vision_skip` | 视觉跳过 | `reason`, `color` |
| `ai_request` | AI 请求 | `model`, `prompt_length` |
| `ai_response` | AI 响应 | `model`, `tokens`, `response` |
| `block_located` | 方块定位 | `color`, `position` |
| `block_gripped` | 方块吸取 | `color`, `pose` |
| `block_placed` | 方块放置 | `color`, `target_color`, `pose` |
| `placement_confirm` | 放置确认 | `color`, `coverage` |
| `stability_check` | 防扰动检查 | `color`, `deviation` |
| `state_change` | 状态转换 | `from`, `to` |
| `config_update` | 配置更新 | `key`, `value` |

**示例日志：**
```json
{"time":"2026-07-20T14:30:00.000","event":"agent_start","version":"0.1.0","config":{"robot_ip":"192.168.1.152"}}
{"time":"2026-07-20T14:30:01.123","event":"wakeup","source":"arm_speech","session_id":"sess-001"}
{"time":"2026-07-20T14:30:01.200","event":"state_change","from":"idle","to":"waiting"}
{"time":"2026-07-20T14:30:01.500","event":"tts_speak","text":"我已就绪，请下达指令","backend":"piper"}
{"time":"2026-07-20T14:30:04.456","event":"asr_result","text":"启动场景识别","input_mode":"live_capture","confidence":0.95}
{"time":"2026-07-20T14:30:04.500","event":"state_change","from":"waiting","to":"executing_task1"}
{"time":"2026-07-20T14:30:04.600","event":"task_start","task":"task1","attempt":1}
{"time":"2026-07-20T14:30:05.012","event":"robot_move","target":"观察位","pose":"0.0,-0.1,0.5,1.0,0.0,0.0,0.0","type":"movej"}
{"time":"2026-07-20T14:30:08.234","event":"vision_capture","type":"card","image_path":"D:/data/images/20260720143008.jpeg"}
{"time":"2026-07-20T14:30:10.567","event":"ai_response","model":"qwen-vl-max","tokens":150,"response":"..."}
{"time":"2026-07-20T14:30:12.890","event":"tts_speak","text":"场景识别完成。场景中包含一个红色苹果和一个白色杯子"}
{"time":"2026-07-20T14:30:15.000","event":"task_done","task":"task1","duration_s":10.4}
{"time":"2026-07-20T14:30:15.100","event":"state_change","from":"executing_task1","to":"idle"}
```

---

## 12. Web GUI 管理界面

### 12.1 功能需求

Web GUI 是 Agent 的操作界面，通过浏览器访问。在比赛中，GUI 主要用于：
- 展示视觉处理界面（符合赛题要求）
- 确认语音交互状态
- 显示大模型分析文本

### 12.2 界面布局

```
┌─────────────────────────────────────────────────────────────┐
│  🤖 具身智能 Agent 控制台                    [系统运行中] 🟢  │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌─────────────────────┐  ┌─────────────────────┐          │
│  │  🦾 AUBO 机器人      │  │  📷 VisionMaster    │          │
│  │  状态: 已连接         │  │  状态: 已连接         │          │
│  │  IP: 192.168.1.152  │  │  IP: 192.168.1.151  │          │
│  │  位姿: 0.1,0.2,0.5  │  │  模式: OpenCV        │          │
│  │  [连接] [停止] [回零] │  │  [连接] [触发拍照]    │          │
│  └─────────────────────┘  └─────────────────────┘          │
│                                                             │
│  ┌─────────────────────┐  ┌─────────────────────┐          │
│  │  🧠 AI Agent        │  │  🎤 语音交互          │          │
│  │  模型: qwen-vl-max  │  │  ARM: 已连接          │          │
│  │  API: 正常           │  │  ASR: 就绪            │          │
│  │  [发送指令]          │  │  TTS: 就绪            │          │
│  └─────────────────────┘  └─────────────────────┘          │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  📋 日志                                              │   │
│  │  [14:30:01] 唤醒词检测: 小具同学                        │   │
│  │  [14:30:04] ASR: "启动场景识别"                         │   │
│  │  [14:30:05] 机器人移动至观察位                           │   │
│  │  [14:30:08] 拍照任务卡                                   │   │
│  │  [14:30:10] AI 解析完成                                  │   │
│  │  [14:30:12] TTS: "场景识别完成..."                       │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  ⚙️ 配置面板                                          │   │
│  │  机器人 IP: [192.168.1.152] 端口: [6666]               │   │
│  │  VM IP:    [192.168.1.151] 端口: [8888]               │   │
│  │  ARM URL:  [http://192.168.1.153:8765]               │   │
│  │  AI URL:   [https://dashscope.aliyuncs.com/...]      │   │
│  │  视觉模式: [OpenCV ▼]  图片目录: [./data/images]       │   │
│  │  [保存配置] [重新加载]                                  │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  🖼️ 图片预览                                          │   │
│  │  [最新拍照图片]  [上一张] [下一张]                       │   │
│  └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

### 12.3 配置面板要求

所有 IP 和端口必须在 GUI 中可调整，包括：
- 机器人 IP 和端口
- VisionMaster/相机 IP 和端口
- EAI_BOX ARM 语音服务 URL
- 大模型 API base_url 和 API key
- 视觉模式选择（VM / OpenCV）
- 图片存储目录
- 语音提供者选择（ARM / Local / Text）

配置修改后实时生效，并持久化保存。

---

## 13. 异常处理矩阵

### 13.1 语音相关异常

| 异常场景 | 检测方式 | 处理方式 | 状态影响 |
|----------|----------|----------|----------|
| ARM 语音服务不可达 | `/health` 返回错误或超时 | 回退 text fallback 模式，GUI 提示 | 语音降级，任务可继续 |
| 唤醒超时 | 启动 ASR 后超时未收到 `asr.final` | 自动重新启动 ASR，最多 3 次 | 保持 WAITING |
| ASR 识别失败 | 收到 `asr.failed` 事件 | TTS 播报"请重新说出指令" | 保持 WAITING |
| ASR 文本不匹配任何触发词 | 文本匹配失败 | TTS 播报"未识别的指令，请重新说出" | 保持 WAITING |
| TTS 播报失败 | `/v1/tts` 返回错误 | 跳过播报，主流程不中断 | 不影响任务执行 |
| WebSocket 断连 | WS 连接断开 | 自动重连，最多 3 次 | 重连期间无法接收事件 |

### 13.2 视觉相关异常

| 异常场景 | 检测方式 | 处理方式 | 状态影响 |
|----------|----------|----------|----------|
| VM 连接失败 | TCP 连接超时 | 检查 VM 是否运行，自动切换 OpenCV 模式 | 视觉降级 |
| VM 通信超时 | 发送 TRIGGER 后无响应 | 重试 3 次，失败切换 OpenCV 模式 | 视觉降级 |
| 图片文件不存在 | 文件夹读取失败 | 重试拍照，3 次后报错 | 任务失败 → ERROR |
| 颜色识别失败 | 颜色置信度低于阈值 | TTS 播报"{color}颜色识别失败，跳过" | 跳过当前指令 |
| 方块未找到 | 轮廓检测无结果 | TTS 播报"{color}颜色方块缺失，跳过" | 跳过当前指令 |
| 覆盖率不明确（30%-70%） | 覆盖率计算 | 再次拍照确认，仍不明确按已占用处理 | 跳过当前指令 |
| 多点采样某角度无法识别 | 该角度检测不到方块 | 使用其他角度的结果 | 不影响 |
| 图片读取失败（路径/格式） | OpenCV 读取异常 | 重试 3 次，仍失败则报错 | 任务失败 → ERROR |

### 13.3 机器人相关异常

| 异常场景 | 检测方式 | 处理方式 | 状态影响 |
|----------|----------|----------|----------|
| 机器人连接失败 | TCP 连接超时 | GUI 提示，等待手动检查 | 任务无法启动 |
| 机器人断连 | TCP 连接断开 | 自动重连，3 次后报错 | 任务失败 → ERROR |
| 运动指令超时 | 发送指令后无响应 | 发送 STOP，播报"机器人运动异常" | 任务失败 → ERROR |
| 吸取失败 | 吸盘未检测到吸取 | 重试 3 次，仍失败则跳过 | 跳过当前指令 |
| 放置覆盖率不足 | 覆盖率 < 70% | 微调重放 3 次，仍失败则跳过 | 跳过当前指令 |

### 13.4 大模型相关异常

| 异常场景 | 检测方式 | 处理方式 | 状态影响 |
|----------|----------|----------|----------|
| API 调用超时 | 请求超时 | 重试 3 次 | 任务失败 → ERROR |
| API 返回错误 | HTTP 状态码非 200 | 重试 3 次，播报"大模型调用失败" | 任务失败 → ERROR |
| 返回 JSON 解析失败 | JSON 解析异常 | 重试 1 次，仍失败则使用原始文本 | 降级处理 |
| 返回内容校验失败 | 颜色不在范围等 | 重试 1 次，仍失败则跳过异常指令 | 跳过异常指令 |

### 13.5 任务执行相关异常

| 异常场景 | 检测方式 | 处理方式 | 状态影响 |
|----------|----------|----------|----------|
| 任务卡识别失败 | 大模型判断内容模糊 | TTS 播报"任务卡识别失败，请确认任务卡位置" | 任务失败 → ERROR |
| 指令解析失败 | 校验失败 | TTS 播报"指令解析失败，请确认任务卡" | 任务失败 → ERROR |
| 方块被扰动 | 防扰动检查 | 重新拍照定位，更新位置 | 继续执行 |
| 全部指令跳过 | 所有指令都被跳过 | TTS 播报"所有指令均无法执行" | 任务失败 → ERROR |
| 任务超时 | 评审时间 5 分钟 | 停止当前任务，播报当前状态 | 演示结束 |

### 13.6 回退策略

当某个模块不可用时，系统的回退策略如下：

```
语音: ARM 不可用 → Text Fallback（文本输入备用）
视觉: VM 不可用 → OpenCV 本地模式
AI: 当前模型不可用 → 重试 3 次 → 任务失败
机器人: 不可用 → 无法继续 → 任务失败
```

---

## 14. 配置管理

### 14.1 配置来源优先级

```
1. 环境变量（最高优先级）
2. .env 文件
3. GUI 配置面板（运行时修改）
4. 代码默认值（最低优先级）
```

### 14.2 配置项完整列表

```env
# ==========================================
# 网络配置（所有 IP/端口可在 GUI 中调整）
# ==========================================
ROBOT_IP=192.168.1.152
ROBOT_PORT=6666
VISION_IP=192.168.1.151
VISION_PORT=8888
ARM_SPEECH_BASE_URL=http://192.168.1.153:8765
ARM_SPEECH_EVENTS_URL=ws://192.168.1.153:8765/v1/events
ARM_SPEECH_TIMEOUT_S=5.0
WEB_HOST=0.0.0.0
WEB_PORT=8000

# ==========================================
# AI 大模型配置
# ==========================================
OPENAI_API_KEY=sk-xxx
OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
OPENAI_MODEL=qwen-vl-max
AI_MAX_RETRIES=3
AI_TIMEOUT_S=30.0

# ==========================================
# 视觉配置
# ==========================================
VISION_MODE=opencv                    # opencv | visionmaster
IMAGE_DIR=./data/images               # 图片存储目录
IMAGE_FORMAT=jpeg                     # 图片格式
CAPTURE_POSITIONS=3                   # 多点采样数
COVERAGE_THRESHOLD_OCCUPIED=0.7       # 覆盖率阈值：已占用
COVERAGE_THRESHOLD_FREE=0.3           # 覆盖率阈值：空闲
PLACEMENT_RETRY_MAX=3                 # 放置重试次数
STABILITY_DEVIATION_THRESHOLD_MM=5.0  # 防扰动偏差阈值 (mm)

# ==========================================
# 语音配置
# ==========================================
SPEECH_PROVIDER=arm                   # arm | local | text
WAKE_WORD=小具同学
ASR_TIMEOUT_S=10.0
TTS_BACKEND=piper
TTS_VOICE=default

# ==========================================
# 任务配置
# ==========================================
TASK_TIMEOUT_S=300                    # 任务总超时（5分钟）
ROBOT_SPEED_DEFAULT=0.5               # 默认速度 m/s
ROBOT_SPEED_PRECISE=0.1               # 精确移动速度 m/s
SAFE_HEIGHT_MM=50                     # 安全高度 mm

# ==========================================
# 日志配置
# ==========================================
LOG_LEVEL=INFO
LOG_DIR=./data/logs
LOG_FORMAT=jsonl                       # jsonl | text
```

### 14.3 配置项说明

**`VISION_MODE`**：
- `opencv`：使用 OpenCV 本地视觉处理
- `visionmaster`：通过 TCP 连接 VisionMaster 获取结果

**`SPEECH_PROVIDER`**：
- `arm`：使用 EAI_BOX ARM 语音服务
- `local`：使用本地麦克风（后续实现）
- `text`：使用文本输入兜底

**`COVERAGE_THRESHOLD_OCCUPIED`**：方块覆盖率超过此值判定为"已占用"  
**`COVERAGE_THRESHOLD_FREE`**：方块覆盖率低于此值判定为"空闲"

---

## 15. 项目目录结构

```
Embodied-Intelligence/
├── .env.example              # 环境变量模板
├── .env                      # 实际环境变量（gitignore）
├── .gitignore                # Git 忽略规则
├── .python-version           # Python 版本锁定（3.13）
├── pyproject.toml            # 项目配置（依赖、构建、uv 镜像源）
├── uv.lock                   # uv 依赖锁文件
├── README.md                 # 项目说明
├── LICENSE                   # 许可证
├── 赛事文件/                  # 竞赛参考文档
│   ├── 2026年...赛题任务书.pdf
│   ├── 脚本接口手册.pdf       # AUBO Lua 脚本接口
│   ├── 视觉算法平台Vision Master.pdf
│   ├── AUBO仿真软件.pdf
│   ├── AUBO用户手册.pdf
│   ├── EAI_BOX使用手册_final.pdf
│   ├── ARM语音服务协议草案.md
│   └── PC_ARM语音服务HTTP_WS部署实施测试文档.md
├── docs/
│   └── superpowers/
│       └── specs/
│           └── 2026-07-20-embodied-agent-design.md  # 本设计文档
├── src/
│   └── embodied_agent/
│       ├── __init__.py           # CLI 入口（click）
│       ├── config.py             # 全局配置管理
│       ├── orchestrator.py       # 任务编排器 + 状态机
│       ├── speech/
│       │   ├── __init__.py
│       │   ├── base.py           # SpeechProvider 抽象接口
│       │   ├── arm_provider.py   # ARM HTTP/WS 语音实现
│       │   ├── local_provider.py # 本地语音实现（后续）
│       │   └── text_provider.py  # 文本兜底实现
│       ├── vision/
│       │   ├── __init__.py
│       │   ├── base.py           # VisionProvider 抽象接口
│       │   ├── config.py         # 视觉参数配置
│       │   ├── image_reader.py   # 图片文件读取（时间戳排序）
│       │   ├── providers/
│       │   │   ├── __init__.py
│       │   │   ├── vm_provider.py   # VisionMaster TCP 适配器
│       │   │   └── cv_provider.py   # OpenCV 本地视觉适配器
│       │   └── detectors/
│       │       ├── __init__.py
│       │       ├── color_detector.py   # 颜色识别（HSV 阈值）
│       │       ├── contour_detector.py # 轮廓/方块位置检测
│       │       ├── tray_detector.py    # 托盘色块检测 + 占用判断
│       │       └── calibrator.py       # 相机标定 + 补偿参数
│       ├── robot/
│       │   ├── __init__.py
│       │   └── aubo_client.py     # AUBO TCP 客户端
│       ├── ai/
│       │   ├── __init__.py
│       │   └── openai_client.py   # OpenAI 协议大模型客户端
│       ├── gui/
│       │   ├── __init__.py        # FastAPI 应用 + 路由
│       │   └── static/
│       │       └── index.html     # 仪表盘 HTML
│       └── utils/
│           ├── __init__.py
│           └── logger.py          # JSONL 时间戳日志
├── tests/
│   ├── __init__.py
│   ├── test_speech.py
│   ├── test_vision.py
│   ├── test_robot.py
│   ├── test_ai.py
│   └── test_orchestrator.py
├── scripts/
│   └── init_env.sh               # 环境初始化脚本
└── data/
    ├── images/                    # 拍照图片存储
    └── logs/                      # 日志文件存储
```

---

## 16. 开发与测试策略

### 16.1 开发阶段

| 阶段 | 内容 | 交付物 |
|------|------|--------|
| Phase 1 | 基础框架搭建 | 项目结构、配置管理、CLI 入口 |
| Phase 2 | 各适配器独立实现 | SpeechAdapter、VisionAdapter、RobotAdapter、AIClient |
| Phase 3 | 任务编排器 | 状态机、任务一/二流程 |
| Phase 4 | Web GUI | 仪表盘、配置面板、日志查看 |
| Phase 5 | 集成测试 | 模拟完整流程 |
| Phase 6 | 现场调试 | 实际硬件联调 |

### 16.2 测试策略

- **单元测试**：每个检测器、适配器的独立功能测试
- **Mock 测试**：使用 mock 对象模拟 ARM、VM、机器人、大模型
- **集成测试**：模拟完整任务一/任务二流程
- **硬件联调**：实际连接 EAI_BOX、机器人、相机进行测试

### 16.3 关键测试场景

1. ARM 语音服务正常 → 唤醒 → ASR → TTS 完整链路
2. ARM 语音服务不可用 → 回退 text fallback 模式
3. 任务一：完整场景识别流程
4. 任务二：完整装配流程（4 条指令）
5. 任务二：完整装配流程（6 条指令）
6. 任务二：颜色识别失败 → 跳过 → 继续
7. 任务二：方块缺失 → 跳过 → 继续
8. 任务二：方块被扰动 → 重新定位 → 继续
9. 任务二：放置覆盖率不足 → 微调重放
10. 机器人运动异常 → 紧急停止 → 状态恢复

---

> **文档版本**：v1.0  
> **最后更新**：2026-07-20  
> **作者**：lscatfish  
> **项目仓库**：`D:\code\Embodied-Intelligence`