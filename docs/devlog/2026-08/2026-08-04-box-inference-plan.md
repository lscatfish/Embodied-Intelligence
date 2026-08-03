# 2026-08-04 盒子端推理（Box-side Inference）设计共识

## 本次会话

- 目标：设计"语音推理位置"双模式（PC 端推理 / 盒子端推理）。盒子端推理 = 把完整语音服务
  （唤醒/VAD/ASR/TTS）部署到 AI 盒子（aarch64 CPU）上运行，前端可切换推理位置并部署。
- 形式：grill-with-docs 逐条确认决策并落文档；未实现代码。

## 修改文件

- `CONTEXT.md`：新增术语「语音推理位置（PC 端推理 / 盒子端推理）」。
- `docs/design/box-inference-plan.md`：新增设计共识文档（已确认决策 1~10 + 事实底账 + 实现清单）。
- `docs/adr/0008-voice-inference-location.md`、`docs/adr/0009-decline-pr166-protocol-layer.md`：新增两个 ADR。
- 分支：`feat/box-speech-inference`（自 main 新建，改动尚未提交）。

## 已确认决策摘要

1. 术语：PC 端推理 / 盒子端推理；禁止"分布式/集中式推理"叫法。
2. 基线：以 main 为基，不引入 PR #166 协议层，借鉴其写法。
3. 盒子端包：`deploy/linux/speech_dist/` 自包含铺平拷贝 + 音频本地化适配。
4. 身份：`eai-speech.service`、端口 8765、远端 `~/MyProj/speech_dist`。
5. 唤醒引擎：与前端 azure/oww 切换同步；azure 参考 `hardware_refs/aubo_dev`。
6. 切换语义：`SPEECH_INFERENCE_LOCATION=pc|box`；SpeechClient 热更新地址；本地服务自动跟随起停；
   切盒子前先查 `/health`；部署按钮随推理位置走；主服务启动不自动拉起语音。
7. 部署与模型：bridge_dist / speech_dist 双文件夹、双 `.env`、双部署流程；模型 manifest 增量同步
   （SHA-256，~1GB 首次全量）；模型目录独立 `~/MyProj/speech_models/`；英文 TTS 不进盒子。
8. ASR：Qwen3-ASR int8，CPU provider，线程数默认 4，不降级。
9. 日志与探活：盒子端日志 WS 推 PC 8081，source=speech，不得阻塞事件循环；GUI 后端代查盒子状态。
10. 收尾：文档同步清单、ADR 0008/0009、PR #166 由新 PR 取代并链接、CLI 对等、前端选择器位置。

## 测试结果

- 未运行测试（纯设计会话，无代码改动）。

## 遗留问题 / 下一步

- 按共识实现（见 plan 文档「实现清单」）：speech_dist 包、GUI 切换与部署、CLI 对等、四组新测试；
- 完成后开新 PR，注明取代 PR #166 并互相链接。
