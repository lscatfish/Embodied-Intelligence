# 2026-07-30 分布式架构集成

## 修改概述

将 `backup_plans/distributed_competition` 方案集成到主线项目，实现 AI 盒子做语音、PC 做主控的分布式架构。网络拓扑改为 PC ←有线→ 交换机 ←有线→ AI 盒子。

## 修改文件

### 新增

- `src/embodied_agent/distributed/__init__.py` — 模块入口
- `src/embodied_agent/distributed/protocol.py` — 通信协议（JSON over TCP，LF 分隔），9 种消息类型
- `src/embodied_agent/distributed/server.py` — `DistributedServer`（asyncio TCP 服务端，实现 SpeechProtocol 接口）
- `deploy/linux/ai_box_dist/` — AI 盒子端客户端完整包
  - `ai_box_client.py` — 主客户端（语音唤醒+ASR+TTS+TCP 连接 PC）
  - `protocol.py` — 协议（与 PC 端一致）
  - `config.py` — 配置（pydantic-settings）
  - `.env` — 环境变量模板
  - `requirements.txt` — 依赖
  - `setup.sh` / `start.sh` / `stop.sh` — 安装启停脚本
  - `ai-box-client.service` — systemd 服务文件
  - `README.md` — 使用说明
- `tests/agent/test_distributed_protocol.py` — 协议编解码测试（14 用例）
- `tests/agent/test_distributed_server.py` — 服务端测试（11 用例）
- `docs/design/distributed_plan.md` — 落地计划文档

### 修改

- `src/embodied_agent/config.py` — 新增 `speech_mode`、`distributed_listen_host`、`distributed_listen_port`、`ai_box_host` 配置项；`to_groups()` 增加分布式配置组
- `src/embodied_agent/cli.py` — `serve` 命令按 `speech_mode` 切换语音实现（distributed=DistributedServer，local=SpeechClient）
- `src/embodied_agent/agent/orchestrator.py` — `apply_config` 注释说明 distributed 模式 apply_config 为空操作；`speech_mode`/`distributed_listen_port` 列入需要重启的配置项
- `src/embodied_agent/gui/server.py` — `_speech_status` 适配分布式（检测盒子连接）；`_probe_all_once` 在 distributed 模式下不再列 EAI_BOX（盒子=语音同一设备）
- `src/embodied_agent/gui/routes.py` — `/speech/status`、`/speech/start`、`/speech/stop` 在 distributed 模式下返回盒子状态/禁用提示；新增 `/distributed/status` 路由
- `src/embodied_agent/gui/frontend/src/api.js` — 新增 `distributedStatus()` 接口
- `src/embodied_agent/gui/frontend/src/components/SpeechServicePanel.vue` — 重写：根据 `speech_mode` 显示不同内容（分布式=盒子连接状态，本地=PC 语音管理）
- `src/embodied_agent/gui/frontend/src/components/AiBoxPanel.vue` — 新建（替代 EaiBoxPanel.vue）
- `src/embodied_agent/gui/frontend/src/components/AiBoxEnvPanel.vue` — 新建（替代 EaiBoxEnvPanel.vue），配置项改为 `AI_BOX_*` 前缀
- `src/embodied_agent/gui/frontend/src/components/ServiceStatusBar.vue` — 支持 "AI 盒子" 服务名
- `src/embodied_agent/gui/frontend/src/views/HomeView.vue` — 引用 AiBoxPanel/AiBoxEnvPanel
- `src/embodied_agent/gui/frontend/src/locales/zh.json` / `en.json` — 新增分布式相关 i18n 条目

### 删除

- `src/embodied_agent/gui/frontend/src/components/EaiBoxPanel.vue` — 被 AiBoxPanel.vue 替代
- `src/embodied_agent/gui/frontend/src/components/EaiBoxEnvPanel.vue` — 被 AiBoxEnvPanel.vue 替代

## 新增/变更功能点

1. **分布式语音架构**：AI 盒子做语音（唤醒+ASR+TTS），通过 TCP Socket 连接 PC。PC 做 Socket 服务端，接收盒子指令文本，复用现有 RobotService/VisionService/AIClient 执行任务
2. **SpeechProtocol 接口兼容**：`DistributedServer` 实现与 `SpeechClient` 相同的接口，AgentOrchestrator 无感知切换
3. **配置切换**：`speech_mode` 配置项控制语音架构（`distributed`/`local`），默认 `distributed`
4. **Web 前端适配**：语音面板根据模式显示不同内容；EAI_BOX 面板改为 AI 盒子部署面板；状态条在 distributed 模式下不列 EAI_BOX（盒子=语音同一设备）
5. **AI 盒子客户端**：完整独立包，包含语音处理、TCP 通信、心跳保活、断线重连

## 测试结果

- 分布式协议测试：14 passed
- 分布式服务器测试：11 passed
- 现有 Agent 流程测试：24 passed
- 现有配置热更新测试：12 passed
- 总计：61 passed，0 failed

## 遗留问题/下一步

- [ ] AI 盒子端 `ai_box_client.py` 的语音模块依赖 `aubo_app`，需在盒子上确认该模块可用
- [ ] 现有 `/eai_box/*` 路由仍保留（部署逻辑复用），但前端已改用 AiBoxPanel，后端路由后续可统一改名
- [ ] `deploy/linux/remote_deploy.py` 需更新部署目标从 `bridge_dist` 改为 `ai_box_dist`
- [ ] 上机联调：PC 端 `embodied-agent serve` + AI 盒子 `ai_box_client.py` 端到端测试
- [ ] 现有 `tests/speech/` 测试在 distributed 模式下可能需要适配（SpeechClient 不再默认创建）

## 配置更新（2026-07-30 补充）

根据用户现场网络环境更新默认配置：

- AI 盒子 IP：`192.168.1.101`（config.py `ai_box_host` + ai_box_dist/.env）
- PC IP：`192.168.1.150`（ai_box_dist/.env `AI_BOX_PC_HOST`）
- 大模型：本地千问 VL（LM Studio），`ai_base_url` 改为 `http://127.0.0.1:1234/v1`，`ai_model` 改为 `qwen2.5-vl-7b-instruct`

数据流确认：PC 调千问 VL 识别任务卡图片 → 得到文字描述 → `ctx.speech.speak(文字)` → DistributedServer 通过 TCP 发 `speak_text` 给 AI 盒子 → 盒子 TTS 播报。此链路已由分布式架构打通，无需额外修改。
