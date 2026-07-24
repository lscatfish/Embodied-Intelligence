# 备用方案（backup_plans）

本目录存放**未启用的备选实现**，仅在主线方案 `src/embodied_agent/` 无法运行时才考虑使用。
这里的代码**不参与主线构建、不被主线引用、不在 CI 测试范围内**。

---

## distributed_competition/ — AI 盒子原生流程（备选）

来源：PR #12（`AiBox` 分支合并，commit `daff998`）。

### 它是什么

一套「**盒子端本地推理**」的早期实现：

- **AI 盒子（Linux）** 跑 `ai_box_real.py` + `ai_box_voice.py`：本地离线唤醒 / VAD / ASR（Qwen3-Sherpa-ONNX）/ TTS（Piper），盒子是「聪明」的客户端。
- **PC（Windows）** 跑 `pc_real_server.py`：TCP Socket 服务端，收到盒子指令后调云端 Qwen-VL / Qwen-Plus 识别图片，再把结果发回盒子播报。
- 通信协议见 `distributed_protocol.py`（TCP `8765`，JSON 消息）。

### 部署目标

| 文件 | 跑在哪 | 说明 |
|------|--------|------|
| `ai_box_real.py` / `ai_box_voice.py` | **Linux AI 盒子** | 依赖 `sounddevice`、`aubo_app`（离线语音），需 `MODELS/` 模型目录 |
| `pc_real_server.py` | **Windows PC** | 依赖 `openai`，调云端 Qwen API |
| `distributed_protocol.py` | 两端共用 | 消息编解码 |

### 与主线 `src/embodied_agent/` 的冲突（启用前必须解决）

1. **端口撞车**：两者都占 `8765`，不能同时运行。
2. **网络假设相反**：本方案 PC 端调**云端** Qwen API，需联网；但比赛现场**不提供网络**（见 AGENTS.md），现场跑不通。主线用本地 LM Studio，离线可用。
3. **依赖被排除**：盒子端依赖 `aubo_dev/aubo_app`，该目录已被 AGENTS.md 排除并 gitignore。
4. **理念已被推翻**：主线已确立「PC 全推理、盒子纯音频桥接（`eai_bridge.py`）」方案，本方案是更早的「盒子本地推理」旧路线。

### 启用前需要修改（已完成）

- 把云端 Qwen API 换成本地 LM Studio（`198.18.0.1:1234`，OpenAI 协议），否则现场无网络不可用。
- 解决与主线 `8765` 端口的冲突。
- `qwen_apikey.txt` 未入库（含密钥，需自备），切勿提交真实密钥。

### 启用后需要修改（未完成）
- 确认 `aubo_dev/aubo_app` 与 `MODELS/` 在盒子上的可用性。

### 可借鉴点

- `distributed_protocol.py` 的消息类型划分（VOICE_COMMAND / TASK_RESULT / SPEAK_TEXT / HEARTBEAT）。
- `ai_box_voice.py` 的离线 VAD / ASR / TTS 实现细节。

> 后续主线对「AI 盒子原生流程」的支持计划，见 GitHub issue #14。
