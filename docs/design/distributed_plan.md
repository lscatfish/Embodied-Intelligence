# 分布式竞赛方案落地计划

## 目标

将 `backup_plans/distributed_competition` 方案集成到主线 `src/embodied_agent/`，实现：
- AI 盒子做语音（唤醒+ASR+TTS 全在盒子本地），通过 TCP Socket 把识别后的文本指令发给 PC
- PC 做主控（Socket 服务端），接收盒子指令，调用现有 RobotService/VisionService/AIClient 执行任务，结果回传给盒子播报
- 网络拓扑：PC ←有线→ 交换机 ←有线→ AI 盒子
- Web 前端只改受影响部分（语音面板/网络面板/EAI_BOX 面板/状态条）

## 架构设计

```
[AI 盒子]                    [交换机]                    [PC 主控]
  语音唤醒/ASR/TTS  ──TCP Socket──>  DistributedServer（asyncio）
  Socket 客户端                    ↓ 消息分发到 AgentOrchestrator
                                   ↓ 复用 RobotService/VisionService/AIClient
                                   ↑ 结果回传给盒子播报
```

### 通信协议（JSON over TCP，LF 分隔）

消息类型：
- 盒子→PC：`voice_command`（语音指令文本）、`wakeup_detected`（唤醒通知）、`heartbeat`
- PC→盒子：`task_result`（任务结果+TTS文本）、`speak_text`（播报文本）、`system_status`

### 关键设计决策

1. **集成到主线 asyncio**：在 `src/embodied_agent/distributed/` 新增模块，与现有 FastAPI/AgentOrchestrator 集成
2. **实现 SpeechProtocol 接口**：分布式服务器实现 `SpeechProtocol`，替代现有 `SpeechClient`，AgentOrchestrator 无感知
3. **配置切换**：`config.py` 新增 `speech_mode` 配置项（`distributed` | `local`），切换语音架构
4. **盒子端代码**：在 `deploy/linux/ai_box_dist/` 新增独立包，轻量依赖（sounddevice + websockets/socket）

## 执行步骤

### 步骤 1：config.py 增加分布式配置项

新增字段：
- `speech_mode: str = "distributed"` — 语音模式（`distributed`=盒子做语音，`local`=PC做语音）
- `distributed_listen_host: str = "0.0.0.0"` — 分布式服务监听地址
- `distributed_listen_port: int = 8766` — 分布式服务监听端口
- `ai_box_host: str = ""` — AI 盒子地址（状态展示用，盒子主动连PC所以PC不需主动连盒子）

### 步骤 2：实现分布式通信模块 `src/embodied_agent/distributed/`

新增文件：
- `__init__.py`
- `protocol.py` — 消息类型定义、编解码（参考 backup_plans/distributed_protocol.py，改为 asyncio 友好）
- `server.py` — `DistributedServer`（asyncio TCP 服务端，实现 SpeechProtocol 接口）
  - 接收盒子连接
  - 解析消息，触发 wakeup/asr 回调
  - 提供 speak/speak_file/wait_for_tts_done 方法（发送 speak_text/task_result 给盒子）
  - 心跳检测
  - 断线重连处理

### 步骤 3：修改 cli.py serve 命令

- 根据 `config.speech_mode` 选择创建 `DistributedServer` 或 `SpeechClient`
- 启动分布式服务端（与 FastAPI 同事件循环）
- 传入 AgentContext 作为 speech

### 步骤 4：修改 Web 后端

- `gui/server.py`：
  - `get_service_status` / `_probe_all_once`：语音状态改为检测分布式服务端是否有盒子连接
  - `LocalSpeechServiceManager` 在 distributed 模式下不启动
- `gui/routes.py`：
  - `/speech/status` 在 distributed 模式下返回盒子连接状态
  - `/speech/start` `/speech/stop` 在 distributed 模式下禁用（语音在盒子上）
  - 保留 `/eai_box/*` 路由但改为部署 AI 盒子客户端

### 步骤 5：修改 Web 前端受影响组件

- `SpeechServicePanel.vue`：
  - distributed 模式下显示"AI 盒子语音"状态（盒子是否连接）
  - 隐藏 PC 语音启停按钮和唤醒引擎选择
  - 显示盒子连接地址和心跳状态
- `EaiBoxPanel.vue` → 改为 `AiBoxPanel.vue`：
  - 部署目标改为 AI 盒子客户端包
  - 显示盒子连接状态
- `EaiBoxEnvPanel.vue`：
  - 配置项改为 AI 盒子客户端所需（PC IP、端口等）
- `ServiceStatusBar.vue`：
  - "语音"状态改为检测盒子连接
  - "EAI_BOX" 改为 "AI 盒子"
- `NetworkPanel.vue`：保持不变（已展示本机 IP，盒子需要连这个 IP）
- `HomeView.vue`：调整组件引用

### 步骤 6：编写 AI 盒子端客户端 `deploy/linux/ai_box_dist/`

独立轻量包：
- `ai_box_client.py` — asyncio Socket 客户端，连接 PC 的分布式服务端
- `voice.py` — 语音唤醒+ASR+TTS（复用 backup_plans 的 aubo_app 依赖）
- `protocol.py` — 协议（与 PC 端 distributed/protocol.py 一致）
- `config.py` — 配置（PC IP、端口、音频参数）
- `.env` — 环境变量模板
- `requirements.txt` — sounddevice + numpy（轻量）
- `setup.sh` / `start.sh` / `stop.sh` — 安装启停脚本
- `README.md` — 使用说明

### 步骤 7：更新测试

- `tests/agent/test_distributed_server.py` — 分布式服务端单元测试
- `tests/agent/test_distributed_protocol.py` — 协议编解码测试
- 修改现有测试适配 speech_mode 配置

### 步骤 8：开发日志

`docs/devlog/2026-07-30-distributed-architecture.md`

## 文件清单

### 新增
- `src/embodied_agent/distributed/__init__.py`
- `src/embodied_agent/distributed/protocol.py`
- `src/embodied_agent/distributed/server.py`
- `deploy/linux/ai_box_dist/` （完整包）
- `tests/agent/test_distributed_server.py`
- `tests/agent/test_distributed_protocol.py`
- `docs/devlog/2026-07-30-distributed-architecture.md`

### 修改
- `src/embodied_agent/config.py` — 新增分布式配置项
- `src/embodied_agent/cli.py` — serve 命令按 speech_mode 切换
- `src/embodied_agent/gui/server.py` — 状态探活适配分布式
- `src/embodied_agent/gui/routes.py` — 语音/EAI_BOX 路由适配
- `src/embodied_agent/gui/frontend/src/components/SpeechServicePanel.vue`
- `src/embodied_agent/gui/frontend/src/components/EaiBoxPanel.vue` → `AiBoxPanel.vue`
- `src/embodied_agent/gui/frontend/src/components/EaiBoxEnvPanel.vue`
- `src/embodied_agent/gui/frontend/src/components/ServiceStatusBar.vue`
- `src/embodied_agent/gui/frontend/src/views/HomeView.vue`
- `src/embodied_agent/gui/frontend/src/api.js`
- `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json`
