# 语音推理位置双模式：PC 端推理与盒子端推理

Status: accepted

语音全链路（唤醒/VAD/ASR/TTS）支持两种推理位置，通过配置 `SPEECH_INFERENCE_LOCATION=pc|box` 切换：
**PC 端推理**（现状，推理在 PC，AI 盒子只做音频采集/播放）与**盒子端推理**（新增，推理与模型全部在
AI 盒子 aarch64 CPU 上运行，PC 仅作为客户端）。盒子端推理部署为 `deploy/linux/speech_dist/` 自包含铺平拷贝包
（复用同一套推理管线代码，仅做音频本地化适配），与 `bridge_dist` 并列、独立 `.env`、独立部署流程。

选择铺平拷贝而非"从 src 生成盒子包"，与仓库既有 `bridge_dist` 约定一致，靠 `speech/AGENTS.md` 的同步纪律维护；
PC 端推理路径零改动，行为完全一致。术语统一为"推理位置（PC 端推理/盒子端推理）"，
避免沿用"分布式/集中式推理"（仓库既有文档中"分布式"含义相反）。
