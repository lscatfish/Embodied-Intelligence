# 系统架构总览

## 比赛目标

2026 具身智能精密装配赛：通过语音唤醒 + 大模型 Agent，让 AUBO 机械臂完成两个任务：

1. **场景识别**：相机拍照 → 大模型识别 → 语音播报
2. **智能装配**：语音下达指令 → 大模型解析 → 视觉定位 → 机械臂抓取放置

## 硬件组成

| 硬件 | 作用 | 连接方式 |
|------|------|----------|
| PC（主控电脑） | 运行 Agent、Web GUI、大模型、PC 语音服务 | — |
| AUBO 协作机械臂 + 电动吸盘 | 执行抓取/放置 | TCP:8888（机器人做服务端，PC 做客户端） |
| 工业单目相机 + 光源 | 拍照、定位方块和托盘 | GigE；可由 VisionMaster 或 MVS SDK 接入 |
| VisionMaster 视觉算法软件 | 备选的采图与检测方案 | TCP:8000 |
| EAI_BOX（AI 边缘盒子） | 只做麦克风采集 + 喇叭播放 | WebSocket（PC 语音服务 `:9765/v1/audio`） |
| 6 个彩色方块 + 6 色托盘 | 比赛道具（红橙黄绿蓝紫） | — |

## 通信拓扑

PC 是唯一决策中心，所有外设通过 TCP/WebSocket 接入：

```
        ┌──────────┐
        │  EAI_BOX │ ← 麦克风/喇叭 + 本地日志推送
        └────┬─────┘
             │ WebSocket /v1/audio (mic → PC, PCM ← PC)
             │ WebSocket log ingest :8081 (logs → PC)
             │
┌────────────┴───────────────────────────────────────────────┐
│                         PC 主控                              │
│                                                              │
│  ┌─────────────┐  ┌─────────┐  ┌─────────────┐  ┌────────┐ │
│  │ PC 语音服务  │  │  AI 大模型 │  │ Agent 主控  │  │ Web GUI│ │
│  │ (独立进程)   │  │(LM Studio)│  │(orchestrator)│  │(:8080) │ │
│  └──────┬──────┘  └────┬────┘  └──────┬──────┘  └───┬────┘ │
│         │              │              │             │      │
│         └──────────────┴──────────────┘             │      │
│                        │                            │      │
│                   ┌────┴────┐                       │      │
│                   │         │                       │      │
│              [vision]   [robot]                     │      │
│                   │         │                       │      │
└───────────────────┼─────────┼───────────────────────┼──────┘
                    │         │                       │
    TCP:8000/GigE   │         │  TCP:8888             │ HTTP/WebSocket
                    │         │                       │
         ┌──────────┴──┐  ┌───┴────────┐     ┌───────┴───────┐
         │VM / 工业相机│  │  AUBO 臂   │     │   浏览器前端   │
         └─────────────┘  └────────────┘     └───────────────┘
```

## 架构总览

当前实现为 **asyncio 原生 + 服务对象/任务对象** 架构：上层 Web GUI / CLI 经 `cli.py` 组合根启动；Agent 主控做薄状态机编排，业务封装在服务对象（robot / vision / speech / ai 等）与任务对象（`agent/tasks/`）中，分层原则与代码地图见 [`src/embodied_agent/AGENTS.md`](../../src/embodied_agent/AGENTS.md)，不在此复制细节。

### 模块导航

| 模块 | 定位 | 详细设计 |
|------|------|----------|
| config | 统一配置层（`AppConfig`/`SpeechConfig`，写入口统一经 `ConfigCommitter`） | [`01-config.md`](01-config.md) |
| vision | VM/OpenCV 检测 + VM/MVS SDK 采图（基坐标绝对坐标输出） | [`03-vision.md`](03-vision.md) |
| robot | 机械臂 async TCP 客户端与抓放服务 | [`04-robot.md`](04-robot.md) |
| speech | 语音双模式全链路（PC 端/盒子端推理） | [`05-speech.md`](05-speech.md) |
| ai | 大模型意图/场景/装配解析（`AIClient`） | [`06-ai.md`](06-ai.md) |
| agent | 薄状态机编排 + 任务对象（任务一/二编排） | [`07-agent.md`](07-agent.md) |
| gui | Web GUI（FastAPI + Socket.IO + Vue 3） | [`08-gui.md`](08-gui.md) |

其余子模块（camera / calibration / motion 等）与顶层公共骨架（net / health / debug）导航见 [`src/embodied_agent/AGENTS.md`](../../src/embodied_agent/AGENTS.md)。

## 比赛流程

任务一/任务二均以任务对象实现（`agent/tasks/scene_task.py`、`assembly/task.py`），完整编排见 [`07-agent.md`](07-agent.md)，此处为简版：

```
唤醒（IDLE）
  │ on_wakeup
  ▼
等待语音/文字指令 → 意图判断（judge_intent）
  ├─ 任务一（SceneRecognitionTask，场景识别）：
  │    拍照位开灯拍照 → 大模型识别场景 → 语音播报 → 回原点
  └─ 任务二（AssemblyTaskRunner，智能装配）：
       拍任务卡2 + 大模型解析装配指令 →（可选 3 点采样建图 + 板对齐）
       → 逐条装配（视觉定位 → 抓取 → 放置）→ 播报完成 → 回原点

复位 / 停止 / 异常任意时刻可打断 → 回 IDLE
```
