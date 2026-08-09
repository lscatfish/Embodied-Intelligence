# 系统架构总览

> **实现演进说明（2026-07-26）**：本文档反映当前 **asyncio 原生 + 服务对象/任务对象** 架构。早期同步架构描述已失效，具体类签名与实现细节以 `src/embodied_agent/` 代码为准。

## 比赛目标

2026 具身智能精密装配赛：通过语音唤醒 + 大模型 Agent，让 AUBO 机械臂完成两个任务：

1. **场景识别**：相机拍照 → 大模型识别 → 语音播报
2. **智能装配**：语音下达指令 → 大模型解析 → 视觉定位 → 机械臂抓取放置

## 硬件组成

| 硬件 | 作用 | 连接方式 |
|------|------|----------|
| PC（主控电脑） | 运行 Agent、Web GUI、大模型、PC 语音服务 | — |
| AUBO 协作机械臂 + 电动吸盘 | 执行抓取/放置 | TCP:8888（机器人做服务端，PC 做客户端） |
| 工业单目相机 + 光源 | 拍照、定位方块和托盘 | 通过 VisionMaster |
| VisionMaster 视觉算法盒 | 图像处理、返回坐标 | TCP:8000 |
| EAI_BOX（AI 边缘盒子） | 只做麦克风采集 + 喇叭播放 | WebSocket（PC 语音服务 `:8765/v1/audio`） |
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
         TCP:8000   │         │  TCP:8888             │ HTTP/WebSocket
                    │         │                       │
         ┌──────────┴──┐  ┌───┴────────┐     ┌───────┴───────┐
         │VisionMaster │  │  AUBO 臂   │     │   浏览器前端   │
         └─────────────┘  └────────────┘     └───────────────┘
```

## 软件分层

| 模块 | 路径 | 状态 | 职责 |
|------|------|------|------|
| **config** | `src/embodied_agent/config.py` | 已实现 | `AppConfig` 统一从 `.env` 加载，支持分组展示与热更新 |
| **agent** | `src/embodied_agent/agent/` | 已实现 | 薄状态机 `AgentOrchestrator` + `AgentContext` + 任务对象 `agent/tasks/` |
| **robot** | `src/embodied_agent/robot/` | 已实现 | `RobotClient`（async TCP）+ `RobotService`（点位/抓放/复位）+ `RobotOperationGate`（跨流程独占租约） |
| **vision** | `src/embodied_agent/vision/` | 已实现 | `VmClient` + `VisionService` + `VmProtocolV2`；视觉只观测，台面模型归 `agent/workspace.py` |
| **ai** | `src/embodied_agent/ai/` | 已实现 | `AIClient`（`AsyncOpenAI`，意图/场景/装配解析） |
| **speech** | `src/embodied_agent/speech/` | 已实现 | PC 语音服务 + EAI_BOX bridge + `SpeechClient` |
| **calibration** | `src/embodied_agent/calibration/` | 已实现 | N 点 Homography 目录/扫点 + 六自由度放置校正 `PlacementCorrectionService` / `PlacementCorrectionStore` |
| **gui** | `src/embodied_agent/gui/` | 已实现 | FastAPI + Socket.IO + 点位管理 + 预检 + 日志查看器 |
| **logging** | `src/embodied_agent/logging_utils.py` | 已实现 | `@logged` 方法级调用/结果/耗时/异常日志 |

## asyncio 原生架构 + 服务对象/任务对象

当前实现全部基于 `asyncio`，禁止在事件循环中调用阻塞 I/O。代码组织为两层：

```
┌─────────────────────────────────────────────────────────┐
│  Web GUI / CLI                                          │
├─────────────────────────────────────────────────────────┤
│  Agent 主控（薄状态机）                                  │
│  AgentOrchestrator：事件 → 意图判断 → 启动任务对象       │
├─────────────────────────────────────────────────────────┤
│  任务对象（agent/tasks/）                                │
│  SceneRecognitionTask / AssemblyTaskRunner              │
│  start() 内按顺序调用各服务对象                          │
├─────────────────────────────────────────────────────────┤
│  服务对象（高阶业务接口）                                │
│  RobotService / VisionService / AIClient / SpeechClient │
│  HomographySweepService / PlacementCorrectionService    │
├─────────────────────────────────────────────────────────┤
│  连接/协议客户端（底层）                                 │
│  RobotClient / VmClient / AsyncOpenAI / websockets      │
├─────────────────────────────────────────────────────────┤
│  config / logging_utils / evidence                      │
└─────────────────────────────────────────────────────────┘
```

**分层原则：**

- 任务对象只调用服务对象的公开方法，不直接操作网络或协议。
- 服务对象封装业务细节（如 `robot.pick_at(pose)`、`vision.find_block(color, pose)`）。
- 新增功能 = 给服务对象加方法 或 新增任务对象；禁止在路由/CLI 里堆过程式逻辑。
- 所有网络调用必须 `await`；同步 CPU 密集操作（如 TTS 合成）放 `run_in_executor`。

## 入口与 CLI

入口定义在 `src/embodied_agent/cli.py`：

| 命令 | 作用 |
|------|------|
| `uv run embodied-agent serve` | 启动 Agent 主控 + Web GUI + 日志采集 |
| `uv run embodied-agent speech pc` | 启动 PC 语音服务（独立进程，GUI 可起停） |
| `uv run embodied-agent speech eai-bridge` | 启动 EAI_BOX 音频桥接（部署后运行在盒子上） |
| `uv run embodied-agent debug vm` | 启动 VisionMaster 冒烟服务端（离线联调） |
| `uv run embodied-agent debug robot` | 启动 AUBO 机械臂冒烟服务端（离线联调） |

> 本项目统一使用 `uv` 管理依赖，禁止裸跑 `uv sync`，语音/开发环境使用 `uv sync --extra speech --extra dev`。详见 `AGENTS.md`。

## 语音链路

语音推理全部在 PC 完成，EAI_BOX 只做音频 I/O：

```
EAI_BOX 麦克风
    │
    ▼
[embodied-agent speech eai-bridge] ──WebSocket /v1/audio──► [PC 语音服务]
    │                                                            │
    │◄───────────────── playback_start + PCM + playback_end ─────┤
    │                                                            ▼
    │                                                    Azure 唤醒词检测
    │                                                    Silero VAD
    │                                                    Qwen3-ASR
    │                                                    Piper TTS
    │                                                            │
    ▼                                                            ▼
喇叭播放                                                    AgentEvent Bus
                                                              │
                                                              ▼
                                                        Agent / Web GUI
```

关键实现：

- **PC 语音服务**（`speech/pc_service.py`）：独立 FastAPI 进程，暴露 `/v1/events`（WebSocket 事件）、`/v1/tts`、`/v1/tts/cancel`、`/v1/audio`（EAI_BOX 音频桥）。
- **EAI_BOX bridge**（`speech/eai_bridge.py`）：运行在盒子上的最小网关，把麦克风 PCM 推给 PC，接收 PC 下发的 PCM 通过 `aplay` 播放；本地日志通过 WebSocket 推送到 PC 日志采集端口。
- **PCM 发送可靠性**（`pc_service.py`）：PC 向 EAI_BOX 发送播报 PCM 时采用 **16 KB 分片**、**单次 `send` 5 秒超时**、**整段最多 3 次重发**；全部失败时主动关闭连接触发盒子重连，避免 TCP 重传黑洞拖死事件循环。
- **循环看门狗取证**（`pc_service.py`）：PC 语音服务内运行事件循环心跳 + `faulthandler` C 级定时器，事件循环冻结超过阈值时 dump 全线程 Python 栈到 `data/logs/loop_dump_*.txt`。
- **Agent 端 `SpeechClient`**（`speech/client.py`）：连接 PC 语音服务的事件流，支持断线自动重连、TTS 请求、`wait_for_tts_done()` 按 `request_id` 精确匹配。
- **GUI 起停**：`gui/speech_service.py` 的 `LocalSpeechServiceManager` 提供 `start()` / `stop()` / `status()`，通过端口反查 PID 强制停止子进程树。

## 配置热更新体系

前端配置面板分组展示所有字段，保存时调用 `POST /api/config`：

```
前端修改 → POST /api/config
              │
              ├── config.update(data)   内存立即生效
              ├── config.save()         增量写回 .env（保留注释与未知行）
              │
              └── 若 Agent 已启动：
                    ctx.apply_config(changed_keys)
                        ├── AIClient.apply_config(...)   标量直接换；连接参数重建 client
                        ├── SpeechClient.apply_config(url)  断开后自动重连新地址
                        ├── VisionService.apply_config(...)  host/port 变化自动重连
                        ├── RobotService.apply_config(...)   断开即惰性重连
                        └── 返回 restart_required 列表
```

`restart_required` 提示用户需要重启服务端的结构性变更，例如 `web_port`、`log_ingest_port`、`vision_backend`。

## 模块级 Debug 体系

三套调试入口相互独立，均只读不修改业务状态：

1. **CLI 冒烟服务**：
   - `embodied-agent debug vm`：启动 `tools/vm_smoke_server`，模拟 VisionMaster 的检测/拍照/已移动状态。
   - `embodied-agent debug robot`：启动 `tools/aubo_smoke_server`，状态化模拟 AUBO 机械臂（`MOVEJ`/`GETPOSE`/运动延迟/错误注入）。
2. **REST API**：`gui/debug_routes.py` 提供 `/api/debug/vision/probe`、`/api/debug/vision/detect`、`/api/debug/vision/capture`，Agent 未启动时返回 503。
3. **Web Debug 页**：前端对应页面直接调用上述 `/api/debug/*` 接口进行模块级冒烟。

## 日志体系

所有日志统一落到 `data/logs/`，JSONL 格式，前端日志查看器支持实时流与历史翻页：

| 来源 | 文件名 | 产生方式 | 前端读取 |
|------|--------|----------|----------|
| Agent | `{YYYYMMDD_HHMMSS}.log` | `AgentLogger` 写入 | `/logs/read?source=agent` |
| PC 语音 | `speech_{ts}.log` | PC 语音服务 `loguru` sink 写入；`FileLogTail` 实时 tail | `/logs/read?source=speech` |
| EAI_BOX | `eai_box_{ts}.log` | EAI_BOX bridge 通过 WebSocket 推送到 `LogIngestServer` | `/logs/read?source=eai_box` |

- 运行时：`gui/log_ingest.py` 监听 `log_ingest_port`（默认 8081）接收 EAI_BOX 日志；`gui/log_tail.py` 周期性 tail PC 语音日志文件。
- 统一归一化：`gui/log_reader.py` 把三个来源统一为 `{time, source, level, message, module, action}` 后推送给前端。
- 方法级日志：`logging_utils.py` 的 `@logged("模块")` 装饰器自动记录调用参数、结果、耗时与异常。

## 工具目录

`tools/` 下每个工具独立成包：

| 工具 | 路径 | 用途 |
|------|------|------|
| `aubo_smoke_server` | `tools/aubo_smoke_server/main.py` | 状态化 AUBO TCP 冒烟服务端，离线跑通任务流程 |
| `vm_smoke_server` | `tools/vm_smoke_server/main.py` | VisionMaster TCP 冒烟服务端，支持区域、拍照固定、已移动物块模拟 |
| `eai_diag` | `tools/eai_diag/main.py` | EAI_BOX 卡死瞬间 SSH 取证（进程/日志/aplay/网络/内存） |
| `benchmarks` | `tools/benchmarks/tts_cpu_vs_gpu.py` | Piper TTS CPU 基准 + ASR unload 副作用复现 |

> 仓库中另有 `speech_mock`、`vm_tcp_test` 等辅助工具，详见 `tools/README.md`。

## 比赛完整流程

### 任务一：场景识别

```
1. 语音唤醒词"小具同学" → PC 语音服务播放"我已就绪，请下达指令"
2. 用户说"开始场景识别" → ASR 转文字 → Agent 意图 task1
3. Agent 播报"开始执行场景识别任务"
4. RobotService 移动到 scene_obs 拍照位，开灯
5. VisionService.capture_task_card() 触发拍照
6. AIClient.analyze_scene(image_path) 生成场景描述（Prompt 目标 ≤40 字，不做截断）
7. SpeechClient.speak(description) 语音播报
8. 保存证据 → 关灯 → 回原点
```

### 任务二：智能装配

```
1. 唤醒 → 用户说装配指令 → ASR 转文字 → Agent 意图 task2
2. 移动到 task_card_obs 拍照位，拍任务卡 2
3. AIClient.parse_assembly(image_path) 解析为 [(方块色, 托盘色), ...]
4. SpeechClient 复述装配指令（create_task 后台并行播报，issue #189）
5. 可选：CAPTURE_POSITIONS=3 时建立装配位置先验（source_area_obs/left/right、target_area_obs/left/right，
   经 MappingStation 站位列表配置化，同标定属主站位复用同一标定层）；它不是 Homography 或完整地图，
   只在多同色候选时参与排序。该步骤与复述并行；进入单步循环前 await recap_task + wait_for_tts_done 收口。
   建图后调用 AssemblyWorkspace.align_at_game_start() 与补偿经验的板位姿锚点比对。
6. 循环执行每一步：
   a. 目标区定位托盘（VisionService.find_tray_detailed，传入 hint_xy 与已放置排除集）
   b. 板位姿跟随单口裁决（BoardPoseFollower.resolve）：无触发则跳过，有触发则全板观测后由
      AssemblyWorkspace.follow_board 裁决，返回继续/中止 + 目标托盘
   c. 源区定位方块（VisionService.find_block_detailed，传入 hint_xy 与已放置排除集）
   d. RobotService.pick_at(block.to_pick_pose(transform))
   e. RobotService.place_at(tray.to_place_pose(transform))
   f. 异色调用 VisionService.confirm_placed() 复测；同色记为“不可视觉判定”并按已完成处理
   g. AssemblyWorkspace.record_placement(...) 更新已放置/占用/排除集
7. 播报"任务已完成" → 回原点
```

状态机：`IDLE → WAITING → EXECUTING_TASK1/EXECUTING_TASK2 → IDLE/ALL_DONE`。任务执行中为可取消的 `asyncio.Task`，停止/复位指令会取消当前任务并触发机器人复位。
