# 盒子端推理（Box-side Inference）设计共识

> 状态：2026-08-04 方案纪要，结论已落地（`deploy/linux/speech_dist/` 盒子端推理包、ADR 0008 推理位置双模式、GUI 推理位置切换均已实现；文中 8765 端口后已迁移为 9765，见 `net/speech_endpoints.py::SPEECH_HTTP_PORT`）；现状以 [`05-speech.md`](05-speech.md) 与代码为准。

> 状态：共识已闭环（2026-08-04，grill-with-docs 会话）｜ 分支：`feat/box-speech-inference`
> 关联：PR #166（借鉴其部署 UI/ops/测试/文档写法，不引入其协议层，新 PR 取代之）、issue #14（验收标准）
> 配套：ADR 0008（推理位置双模式）、ADR 0009（拒绝 PR #166 协议层）、devlog 2026-08-04-box-inference-plan；OWW→KWS 替换见 issue #234 与 docs/devlog/2026-08/2026-08-04-kws-wakeup-engine.md。

## 背景

语音服务（唤醒/VAD/ASR/TTS 全链路）目前运行在 PC（`src/embodied_agent/speech/pc_service.py`，FastAPI 8765），
AI 盒子只跑 `deploy/linux/bridge_dist` 做音频采集/播放。目标：支持把整套语音推理服务部署到 AI 盒子上
（CPU 推理），PC 端与前端可切换推理位置。

## 已确认决策

1. **术语（语音推理位置）**：PC 端推理（当前方式：推理在 PC，盒子只做麦克风采集/喇叭播放）与
   盒子端推理（新增：推理与模型全部在 AI 盒子 CPU 上运行，PC 仅作为客户端）。
   禁止使用"分布式推理/集中式推理"称呼（仓库既有文档中"分布式"含义相反）。已同步 `CONTEXT.md`。
2. **技术基线**：以当前 `main` 为基开发；不合并 PR #166 的 `distributed/` 协议层与 `ai_box_dist`；
   按 PR #166 的写法新增部署包、GUI ops、前端视图、测试与文档。
3. **盒子端部署包**：`deploy/linux/speech_dist/`，自包含铺平拷贝（复用同一套推理管线代码，
   仅做音频本地化适配）；同步纪律扩展写入 `speech/AGENTS.md`；PC 端推理路径代码零改动。
4. **落地身份**：包目录 `speech_dist`；systemd 用户服务 `eai-speech.service`；
   盒子服务监听 `0.0.0.0:8765`（HTTP/WS 同端口，与 PC 端同端口但不同机器，`SpeechClient` 只改 host）；
   远端安装目录 `~/MyProj/speech_dist`。
5. **唤醒引擎**：与前端界面同步（前端已有 azure/kws 切换，`/speech/env`）；盒子端 azure 实现参考
   `hardware_refs/aubo_dev`（`aubo_app/adapters/speech/` + `tools/arm_speech_service/`）。
6. **推理位置切换语义（前端）**：
   - 新增配置 `SPEECH_INFERENCE_LOCATION=pc|box`（写 PC 侧 `.env`，沿用 `gui/ops` 编辑机制），
     GUI 提供 `GET/POST /speech/inference-location`；
   - 切换动作：记录盒子 IP → `SpeechClient.apply_config(base_url)`（pc→`http://127.0.0.1:8765`，
     box→`http://<box-ip>:8765`）→ 本地 pc_service 生命周期自动跟随（box→停，pc→起）；
   - 切到盒子端推理前先请求盒子 `/health`，未部署/未运行则提示先部署并停留在当前模式；
   - 部署按钮跟着推理位置走（盒子端推理→部署 `speech_dist`+模型；PC 端推理→部署 bridge_dist）；
   - 手动 `/speech/start|stop` 按钮保留作兜底；
   - **主服务（GUI 总服务）启动时不得自动拉起语音服务**——语音只由用户显式操作（切换或点启动）触发。
7. **部署流程与模型传输（两种模式完全分离）**：
   - `deploy/linux/` 下两个独立文件夹与两套独立部署流程：`bridge_dist`（PC 端推理的盒子端音频桥）与
     `speech_dist`（盒子端推理的完整语音服务）；各自独立的 `.env`（`bridge_dist/.env`、`speech_dist/.env`），
     GUI 编辑与部署入口按部署目标区分；
   - 部署链路：传代码 → 传模型 → `setup.sh` 经 PC 18080 代理安装 aarch64 wheels → 写 `.env`
     （模型路径/provider=cpu/线程数/端口 8765/唤醒引擎）→ systemd `eai-speech.service` → enable-linger →
     启动 → 请求盒子 `/health` 验证；
   - 模型传输：manifest（相对路径 + SHA-256）增量同步，首次全量（约 1GB），之后跳过未变化文件，
     提供"强制重传模型"兜底；
   - 盒子端模型目录独立于代码包：`~/MyProj/speech_models/`（ASR/TTS/VAD/唤醒/应答 WAV），
     `speech_dist/.env` 的 `AUBO_SPEECH_*` 路径指向它，重部署代码不清模型；
   - 模型范围：ASR 全套 + VAD + 中文 TTS + 唤醒应答 WAV 必传；Azure 唤醒表与 KWS 模型都传
     （合计 <10MB，前端切唤醒引擎无需重部署）；英文 TTS 模型不进盒子。
8. **CPU 性能与 ASR**：盒子内存充足；ASR 默认并长期使用 Qwen3-ASR int8（与 PC 端一致），
   `provider=cpu`、解码线程数可调（默认 4）、解码后 unload 释放内存；**不规划模型降级**，
   识别延迟以现场实测为准。
9. **日志与探活**：
   - `speech_dist` 内置日志推送组件（复用 `eai_bridge` 的日志 WS 推送逻辑），日志推 PC 8081，
     source=**speech**（兼容前端语音日志过滤与 `speech_*.log` 命名；EAI_BOX 心跳沿用被动推送）；
   - 日志推送不得阻塞语音服务事件循环（队列 + 独立 writer 任务/线程）；
   - GUI 后端代查盒子状态：盒子端推理时 `/speech/status` 返回推理位置 + 盒子服务状态
     （HTTP `/health` + `systemctl is-active`）；HTTP 探测 async、SSH 经 `asyncio.to_thread`，
     禁止事件循环内阻塞调用。
10. **收尾确认（文档/ADR/PR 处置/CLI/前端位置）**：
    - 文档同步清单：`speech/AGENTS.md`（同步纪律扩到 speech_dist）、`deploy/linux/README.md`（新包部署指南）、
      `gui/AGENTS.md`（新 API/事件表）、根 `AGENTS.md`（deploy 目录速查表）、
      `docs/devlog/2026-08/2026-08-04-box-inference-plan.md`、本文档定稿；
    - ADR：0008（语音推理位置双模式 + 盒子端包铺平拷贝策略）、0009（拒绝 PR #166 协议层）已建；
    - PR #166 处置：不立即关闭；本分支开发完成后开新 PR，在新 PR 中注明取代 #166 并互相链接，合入后关闭 #166；
    - CLI 对等：扩展 `deploy/linux/remote_deploy.py` 支持 speech 目标（与 GUI 版同逻辑）；
    - 前端位置：推理位置选择器放"语音服务"面板；盒子部署（含模型同步进度）沿用 EAI_BOX 部署区并扩展
      目标选择（bridge / speech）。

## 实现清单（后续实施顺序）

1. `deploy/linux/speech_dist/`：铺平拷贝 speech 推理管线（pc_service 适配本地音频源/播放、engines、
   session、vad、config、protocol、audio_io、日志推送组件）+ `setup.sh`（aarch64 wheels 走 PC 18080 代理）+
   `.env` 模板 + `start.sh/stop.sh` + systemd unit 模板 + README。
2. `gui/ops`：speech_dist 部署器（复用 `EaiBoxDeployer` 骨架，增加模型 manifest 增量传输：sha256 清单 +
   远端比对 + 强制重传）；speech_dist 独立 `.env` 编辑模块（沿 `gui/ops/env_file.py` 先例）。
3. `gui/api` + 前端：`/speech/inference-location` GET/POST；切换编排（本地服务自动起停 +
   `SpeechClient.apply_config` + 盒子 `/health` 前置校验）；部署按钮按推理位置选目标；推理位置选择器
   放语音面板；EAI_BOX 部署区扩展目标选择。
4. speech 侧接线：`SpeechClient` 地址来源接 `SPEECH_INFERENCE_LOCATION` + 盒子 IP 配置；主服务启动不自动拉起语音。
5. `deploy/linux/remote_deploy.py`：扩展 speech 目标（CLI 对等）。
6. 测试：`tests/embodied_agent/speech/test_box_speech_pipeline.py`、`tests/embodied_agent/gui/test_inference_location.py`、
   `tests/embodied_agent/gui/test_speech_box_deploy.py`、`tests/embodied_agent/speech/test_box_log_push.py`；现有测试保持全绿；
   真实模型集成测试沿用 skipif。
7. 文档同步 + devlog 更新 + 开新 PR（链接并取代 #166）。

## 事实底账（调研结论）

- 当前 main：PC 推理 + 盒子桥接；GUI 已有 `/eai_box/deploy`（paramiko + PC 18080 代理 + systemd `eai-bridge.service`）。
- PR #166（未合）：`distributed/` WS 协议 + `ai_box_dist` 客户端 + `DeployView.vue` + `speech_mode` 配置，与 main 现有桥接链路功能重复。
- issue #14：验收标准即"src 支持以配置切换 PC 全推理与盒子本地推理"；该目标已通过 `speech_dist` 方案落地。
- 盒子硬件：黑芝麻智能开发板，Ubuntu aarch64（A78 集群 + NPU），Python 3.10，root/bst2025。
- 模型体积（`speech_models/`）：ASR 约 938MB（encoder 174MB + decoder 722MB + frontend 42MB + tokenizer）、
  TTS 中文 60MB、VAD 1.7MB、Azure 唤醒表 4.6MB、KWS 模型约 3MB、唤醒应答 WAV 若干。
- 现有测试骨架：`tests/embodied_agent/speech/`（SpeechPipeline mock 引擎、SpeechClient、service manager、wakeup/session/vad、qwen3_asr/piper 真实模型 skipif）、
  `tests/embodied_agent/gui/`（fake paramiko 部署路由、speech_env、service_status、log_ingest/heartbeat）。
