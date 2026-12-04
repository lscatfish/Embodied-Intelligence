# Embodied Intelligence Agent

2026 年中国大学生机械工程创新创意大赛「具身智能精密装配赛」—— PC 主控 Agent、AUBO 机器人模拟程序与语音交互脚本。

## 项目概览

本项目是 2026 年中国大学生机械工程创新创意大赛「具身智能精密装配赛」的完整参赛工程：一台 PC 作为主控，经局域网驱动 AUBO 协作机器人（末端搭载电动吸盘 + 工业单目相机），以语音唤醒与自然语言交互触发任务，由大模型解析任务卡指令，完成物块识别与精准装配。

**运行形态**：真机形态由 PC 主控、AUBO 协作机器人、工业单目相机与 EAI_BOX 语音盒子（盒子端推理）组成；无真机时使用仓库内置仿真器开发调试与回放验证。

**运行流程**（比赛场景全自动，官方任务书见 `docs/`）：

1. 语音唤醒「小具同学」→ 机器人回应「我已就绪，请下达指令」
2. 相机识别裁判随机发放的任务卡（任务卡 1 / 任务卡 2）
3. 大模型解析任务内容，语音复述后启动任务
4. 拍照 → 视觉识别 → 规划 → 抓取放置，完成后语音播报

比赛考察两大任务：

- **任务一 · 场景识别**：识别任务卡 1 的场景内容，结合相机现场画面完成场景初始化解析，并通过语音播报。
- **任务二 · 智能装配**：识别任务卡 2 的装配指令（6 个方块颜色 × 对应托盘色框 × 装配顺序），按序把红、橙、黄、绿、蓝、紫方块放入托盘对应色框。

**仓库组成**：`src/` 三大顶层包——`embodied_agent/`（Agent 主控与网页控制台 GUI）、`simulator/`（仿真世界）、`robot_protocol/`（中立协议底座），外加语音（kws + TTS）、仿真渲染（WebGL/OptiX）、辅助工具包与文档库，详见下文「项目结构」。

**技术栈**：Python 3.13（`uv` 管理环境）+ Click CLI + 异步 I/O + 网页控制台 GUI + AUBO 运动控制 + VisionMaster 视觉协议 / 海康 MVS SDK 直连 + sherpa-onnx 语音唤醒 + 大模型（本地/云端）+ 仿真器（WebGL/OptiX 渲染、MuJoCo 物理）。

## 核心能力

- **语音交互**：sherpa-onnx 语音唤醒（唤醒词「小具同学」）+ 语音识别 + TTS 播报，文本输入仅作备用
- **视觉识别**：任务卡 / 方块 / 托盘识别；多高度扫点标定的全局相机模型，像素↔世界坐标精确换算
- **全自动装配**：任务一场景识别、任务二按序装配，内置放置校正与误差修正体系
- **仿真器**：AUBO 模拟 + 3D 物理 + WebGL/OptiX 渲染，无真机即可开发调试与回放验证
- **控制台 GUI**：网页端状态监控、人工微调、标定操作

## 项目结构

> 下表是顶层目录的 onboarding 快照，**定期刷新**；日常变更以根 [AGENTS.md](AGENTS.md) 及各自子目录的 `AGENTS.md` 为当前真相源。

| 目录 / 文件 | 作用 |
| ------ | ------ |
| [`src/`](src/AGENTS.md) | 源码：`embodied_agent/`（Agent 主控）、`robot_protocol/`（中立协议底座）、`simulator/`（仿真世界） |
| [`tests/`](tests/AGENTS.md) | 测试树，按 src 三大顶层包分块；断言只走公开接口 |
| [`tools/`](tools/README.md) | 独立辅助工具包（语音 mock、视觉协议测试、基准脚本等），每工具带 README |
| [`native/`](native/AGENTS.md) | OptiX/CUDA 生产渲染 sidecar wheel（`simulator_optix/`） |
| [`docs/`](docs/AGENTS.md) | 文档库：设计文档、ADR、开发日志、标定指南、第三方许可清单 |
| [`assets/`](assets) | 预合成语音素材（`speech/*.wav`） |
| [`deploy/`](deploy/AGENTS.md) | 部署到 EAI_BOX 的 Linux 包（音频桥接 + 盒子端推理 + 一键 SSH 部署） |
| [`simulator_materials/`](simulator_materials) | 仿真材质档案（glTF metallic-roughness JSON） |
| [`kws/`](kws/README.md) | sherpa-onnx 语音唤醒脚本与测试样本（模型不入库） |
| [`backup_plans/`](backup_plans/README.md) | 未启用的备选实现（仅主线无法运行时考虑） |
| `simulator.yaml` | 仿真器配置（工具头安装参数、碰撞钳制、光照、渲染后端） |
| `.githooks/` | 随仓库提交的 git hooks（LFS 集成 + worktree uv 环境同步） |
| `.github/` | CI 工作流与 PR 模板 |
| `AGENTS.md` | 全局开发规则（坐标/角度约定、依赖方向、测试纪律、提交规范） |
| `CONTEXT.md` | 领域术语表（glossary） |
| `CHANGELOG.md` | 版本变更日志 |

## 快速开始

**前置**：Python 3.13 + [uv](https://docs.astral.sh/uv/)。本项目只允许用 `uv` 管理环境与依赖。

```bash
# 安装依赖（必须带全 extras，缺 extras 会卸载可选依赖）
uv sync --extra speech --extra dev --extra vision --extra webgl --extra optix

# 运行 Agent CLI
uv run embodied-agent --help

# 运行仿真器 CLI
uv run embodied-sim --help

# 运行测试
uv run pytest tests/ -v
```

## 文档导航

- [CONTEXT.md](CONTEXT.md) —— 项目领域术语表
- [`docs/`](docs/AGENTS.md) —— 设计文档（`design/`）、架构决策记录（`adr/`）、开发日志（`devlog/`）、标定指南（`calibration/`）、第三方许可（`THIRD_PARTY_LICENSES.md`）
- [官方赛题任务书](docs/2026年中国大学生机械工程创新创意大赛具身智能精密装配赛赛题任务书.md) —— 赛事业务目标与规则的权威来源
- [CHANGELOG.md](CHANGELOG.md) —— 版本变更日志

## 开发约定

- [AGENTS.md](AGENTS.md) —— 全局开发规则（必须遵守，含强制项）
- [`tests/AGENTS.md`](tests/AGENTS.md) —— 测试分层模型与纪律
- [`tools/AGENTS.md`](tools/AGENTS.md) —— 工具包约定与依赖方向
- 各子目录 `AGENTS.md` —— **模块文档先行**：进入任何模块目录改代码前先读该目录的 `AGENTS.md`

## License

Copyright 2026 The Embodied-Intelligence Contributors

本项目源码与随仓分发的资产（含 `assets/speech/` 预合成语音）以 [Apache License 2.0](LICENSE) 发布。第三方声明见 [NOTICE](NOTICE)。

依赖库、运行时模型与第三方素材的许可见 [docs/THIRD_PARTY_LICENSES.md](docs/THIRD_PARTY_LICENSES.md)（含分发边界与合规说明）。

## 附注：为什么仓库体积如此的大

仓库中存在部分大型二进制垃圾文件。但出于保留仓库 issue 和 pr 内容保留的需求，我们在 #163 左右时候取消了复写仓库中垃圾文件的决定，因为这些垃圾文件从 pr #1 被引入，对仓库影响过大。

## 代码的组织和bugs

代码由vibe coding而成，缺少人的审核，必然会有很多不合理的机制和bugs。
