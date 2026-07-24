# 系统架构总览

## 比赛目标

2026 具身智能精密装配赛：通过语音唤醒 + 大模型 Agent，让 AUBO 机械臂完成两个任务：
1. **场景识别**：相机拍照 → 大模型识别 → 语音播报
2. **智能装配**：语音下达指令 → 大模型解析 → 视觉定位 → 机械臂抓取放置

## 硬件组成

| 硬件 | 作用 | 连接方式 |
|------|------|----------|
| PC（你的电脑） | 主控大脑，运行所有 AI 推理和 Agent 逻辑 | — |
| AUBO 协作机械臂 + 电动吸盘 | 执行抓取/放置动作 | TCP:8888 |
| 工业单目相机 + 光源 | 拍照、定位方块和托盘 | 通过 VisionMaster |
| VisionMaster 视觉算法盒 | 图像处理、返回坐标 | TCP:8000 |
| EAI_BOX（AI 边缘盒子） | 只做麦克风采集 + 喇叭播放 | WebSocket:8765 |
| 6 个彩色方块 + 6 色托盘 | 比赛道具（红橙黄绿蓝紫） | — |

## 通信拓扑

所有外设通过 TCP/WebSocket 连接到 PC 主控，PC 是唯一决策中心：

```
        ┌──────────┐
        │  EAI_BOX │ ← 只做音频 I/O（麦克风+喇叭）
        └────┬─────┘
             │ WebSocket:8765
             │
┌────────────┴───────────────────────────────────────┐
│                    PC 主控                           │
│                                                     │
│  [speech] ←→ [ai/大模型] ←→ [agent 主控状态机]     │
│                                    │                │
│                               ┌────┴────┐          │
│                               │         │          │
│                          [vision]   [robot]        │
│                               │         │          │
│                          [gui/web 前端]             │
└───────────────────────────────┼─────────┼──────────┘
                                │         │
                     TCP:8000   │         │  TCP:8888
                                │         │
                     ┌──────────┴──┐  ┌───┴────────┐
                     │VisionMaster │  │  AUBO 臂   │
                     └─────────────┘  └────────────┘
```

## 软件模块

> ⚠️ **实现演进说明（2026-07-24）**：本系列设计文档写于同步架构时期。当前实现已演进为
> **asyncio 原生 + 服务对象/任务对象** 架构（见 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md`
> 与 `docs/devlog/2026-07-24-async-refactor-and-speech-fixes.md`）：
> 各模块包内新增服务对象（`robot/service.py`、`vision/service.py`）封装高阶方法；
> 任务流程在任务对象（`agent/tasks/`）中编排；orchestrator 只做状态机与事件分发。
> 设计文档中的类接口以"职责划分"为准继续有效，具体签名以代码为准。

| 模块 | 路径 | 当前状态 | 职责 |
|------|------|----------|------|
| **config** | `src/embodied_agent/config.py` | ✅ 已实现 | 统一 IP/端口配置，从 .env 加载 |
| **speech** | `src/embodied_agent/speech/` | ✅ 已实现 | 唤醒、VAD、ASR、TTS（PC推理 + EAI_BOX音频）+ SpeechClient |
| **vision** | `src/embodied_agent/vision/` | ✅ 已实现 | VmClient（async）+ VisionService（检测/消歧/解算/复测） |
| **robot** | `src/embodied_agent/robot/` | ✅ 已实现 | RobotClient（async）+ RobotService（点位/抓放/复位） |
| **ai** | `src/embodied_agent/ai/` | ✅ 已实现 | AIClient（AsyncOpenAI，场景/意图/装配解析） |
| **agent** | `src/embodied_agent/agent/` | ✅ 已实现 | 薄状态机 orchestrator + 任务对象 tasks/ + 证据 evidence |
| **gui** | `src/embodied_agent/gui/` | ✅ 已实现 | Web 前端（Socket.IO）+ 分级日志 + 点位管理 |
| **logging** | `src/embodied_agent/logging_utils.py` | ✅ 已实现 | `@logged` 装饰器：方法级调用/结果/耗时/异常日志 |

## 分层设计

```
┌─────────────────────────────────────────────────────┐
│  gui（Web 前端）— 展示状态、日志，发送启动/中止指令    │
├─────────────────────────────────────────────────────┤
│  agent（主控状态机）— 编排任务流程、错误恢复           │
├─────────────────────────────────────────────────────┤
│  业务模块：speech / vision / robot / ai              │
│  各自封装协议细节，对上暴露简单接口                    │
├──────────────────── SEAM（接缝）────────────────────┤
│  transport（连接层）— TCP 帧处理、重连、超时           │
│  只负责"接受/建立连接"并暴露 send/receive 接口        │
├─────────────────────────────────────────────────────┤
│  config（配置层）— 所有 host/port 从 .env 加载        │
└─────────────────────────────────────────────────────┘
```

**核心原则：**
- 业务模块不感知 IP 地址，只调用 transport 接口
- 修改 IP 只改 .env，代码零改动
- 开发阶段用 mock transport 替代真实硬件

## 比赛完整流程

### 任务卡1：场景识别

```
1. [speech] 唤醒词"小具同学" → 回复"我已就绪，请下达指令"
2. [speech] 用户语音下达任务 → ASR 转文字
3. [ai] 大模型判断为任务卡1
4. [vision] 控制相机拍照 → 获取图像
5. [ai] 大模型识别场景中的物体，生成描述文本
6. [speech] TTS 语音播报识别结果
7. [gui] 显示识别结果和日志
```

### 任务卡2：智能装配

```
1. [speech] 唤醒 → 用户语音下达装配指令
2. [ai] ASR → 大模型解析为结构化指令 [(方块色, 托盘色), ...]
3. [speech] TTS 复述确认指令
4. 循环执行每一步：
   a. [vision] 拍照 → 检测目标方块坐标
   b. [vision] 检测目标托盘坐标
   c. [robot] 移动到方块 → 吸取 → 移动到托盘 → 放置
   d. [gui] 更新进度
5. [speech] "装配任务完成"
6. [robot] 回到初始等待位置
```

## 开发策略

- 所有外设用 mock 服务模拟（虚拟 IP + 协议响应）
- 自底向上：config → transport → 业务模块 → agent → gui
- 每个模块可独立测试，不依赖真实硬件

## 待细化文档

- [ ] `01-config.md` — 配置层详细设计
- [ ] `02-transport.md` — 连接层详细设计（TCP 帧协议、mock 方案）
- [ ] `03-vision.md` — 视觉模块详细设计（VisionMaster 交互、坐标解算）
- [ ] `04-robot.md` — 机械臂模块详细设计（AUBO 协议、运动流程）
- [ ] `05-speech.md` — 语音模块现状与扩展需求
- [ ] `06-ai.md` — 大模型模块设计（prompt、输出格式、本地/云端）
- [ ] `07-agent.md` — Agent 状态机设计（状态转移、错误处理）
- [ ] `08-gui.md` — Web 前端设计（Socket.IO 事件、页面布局）
