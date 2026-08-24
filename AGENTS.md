# AGENTS.md

## 语言与风格

- **AGENTS.md 内容不叙事，只讲规则**：正文只保留可直接执行的约束/要求，不写背景介绍、过程叙述、历史缘由；确有需要展开的内容放 `docs/` 对应文档并留链接
- 所有输出、代码注释、commit message 使用简体中文。
- Ruff 配置：target py313，lint select E/F/I/N/W，ignore 含 E501（长行交评审把关）；格式由 `ruff format` 统一。

## 开发命令

> **强制规则：本项目只能使用 `uv` 管理 Python 环境和依赖。**禁止 `pip install`、`conda`、`virtualenv`、`poetry` 等任何其他包管理器；所有 Python 命令必须 `uv run` 执行。

> **⚠️ 禁止裸跑 `uv sync`（不带 `--extra`）**：会卸载 `speech`/`dev` 可选依赖。**必须带全 extras 同步**：`uv sync --extra speech --extra dev --extra vision --extra webgl`；误裁后同命令恢复；onnxruntime 版本错配时加 `--reinstall-package onnxruntime-gpu`。

```bash
# 安装依赖（唯一方式）
uv sync --extra speech --extra dev --extra vision --extra webgl

# Lint（先做）
uv run ruff check src/ tests/

# 格式化（先做）
uv run ruff format src/ tests/

# 运行 CLI
uv run embodied-agent --help

# 运行测试（先格式化，只改代码时跑）
uv run pytest tests/ -v

# 启用随仓库 git hooks（新环境 clone 后执行一次；LFS 段维护以 .githooks/ 为准，勿再依赖 git lfs install）
git config core.hooksPath .githooks
```

## 架构

> **⚠️ 坐标系与角度约定（强制）**：所有坐标、角度、旋转代码遵循
> [`docs/design/coordinate-system.md`](docs/design/coordinate-system.md)（基/图像/世界坐标系轴向、角度符号、转换链路）。

**异步架构（asyncio）+ 服务对象/任务对象 OOP**：任务对象编排，服务对象暴露高阶方法；加功能 = 给服务对象加方法 / 加任务对象。

| 链路 | 端口 | 协议 | 角色 |
| ------ | ------ | ------ | ------ |
| AUBO 机械臂 ↔ PC | 8888 | LF 分隔 ASCII | 臂=服务端, PC=客户端 |
| PC ↔ VisionMaster | 8000 | CRLF 分隔 ASCII | PC=客户端, VM=服务端 |
| EAI_BOX ↔ PC | 8765 | WebSocket (JSON+PCM) | PC 端推理：盒子=客户端, PC=FastAPI 服务端 |
| PC ↔ EAI_BOX | 8765 | HTTP/WS 语音服务 | 盒子端推理：盒子=服务端（推理在盒子 CPU）, PC=客户端 |
| EAI_BOX → PC 日志 | 8081 | WebSocket (JSONL) | 盒子推送，PC 落盘 |

> **⚠️【强制】模块文档先行**：进入任何模块目录改代码前，必须先读该目录的 `AGENTS.md`。

| 模块 | 定位 | 文档 |
| ------ | ------ | ------ |
| `src/embodied_agent/` 顶层 | cli/config/health/net 等公共骨架（net 收编 HTTP 语音端点值对象 `SpeechEndpoints`；health 探活描述符注册表化） | [AGENTS.md](src/embodied_agent/AGENTS.md) |
| `src/robot_protocol/` | 中立协议底座：线路协议原语（`RobotPose`、姿态数学、`SpeedGear`、`limits.py`）与共享数学/词汇表（`colors`、`workspace_keys`、`placement_math`、`compensation_math`、`waypoint_names`）；纯值/纯数学/常量、无 I/O（ADR 0017） | — |
| `src/simulator/` | 仿真世界模型与坐标骨架（config/world/render/motion/net/store 子包） | [AGENTS.md](src/simulator/AGENTS.md) |
| `agent/` | 薄状态机编排 + 任务对象（事件 → judge_intent → 任务对象 → 可取消 Task） | [AGENTS.md](src/embodied_agent/agent/AGENTS.md) |
| `robot/` | 机械臂 async TCP 客户端与抓放服务、位姿合成 | [robot/AGENTS.md](src/embodied_agent/robot/AGENTS.md) |
| `vision/` | VM/OpenCV 双后端检测服务（基坐标输出） | [vision/AGENTS.md](src/embodied_agent/vision/AGENTS.md) |
| `camera/` | 全局相机模型：多高度标定/畸变自标定/任意位姿解算 + 单文件持久化/指纹/热更新，vision 与 calibration 共同下游 | [camera/AGENTS.md](src/embodied_agent/camera/AGENTS.md) |
| `calibration/` | 标定数学与会话编排（放置校正/补偿/板位姿/垂直度/单应） | [calibration/AGENTS.md](src/embodied_agent/calibration/AGENTS.md) |
| `motion/` | 运动动作目录、配置快照与流程语义（flows） | [motion/AGENTS.md](src/embodied_agent/motion/AGENTS.md) |
| `speech/` | 语音双模式全链路（PC 端/盒子端推理；ADR 0008，部署包见 [deploy/AGENTS.md](deploy/AGENTS.md)） | [speech/AGENTS.md](src/embodied_agent/speech/AGENTS.md) |
| `gui/` | Web GUI：FastAPI + Socket.IO + Vue 3 前端 | [gui/AGENTS.md](src/embodied_agent/gui/AGENTS.md) |

源码在 `src/embodied_agent/`，hatchling 构建，入口 `embodied_agent:cli`（Click）。Agent 最新稳定代码在 building 分支，simulator 最新稳定代码在 sim 分支；开发进入对应分支开新分支。

## 重要约束

- **⚠️ `src/` 与 `tools/` 依赖方向（强制）**：`src/` 禁止静态 import `tools/`；`tools/` 可复用 `src/` 公共能力，但不得创建/修改 `src/` 文件或要求新增接口。细则见 [tools/AGENTS.md](tools/AGENTS.md)
- **面向对象范式（强制）**：业务封装为服务对象/任务对象，新功能 = 加方法/加任务对象，不在路由/CLI 堆过程式逻辑
- **插拔式模块化（强制方向）**：能力原子化、流程编排动作序列化、算法开关化、运动控制模块化；新模块从第一天起按插拔边界设计，旧模块按里程碑分期迁移，不做一次性大重构。设计规范与验收清单见 [`docs/design/11-pluggable-module-spec.md`](docs/design/11-pluggable-module-spec.md)（新模块设计前必读）；落地追踪锚点 [常开指导 #680](https://github.com/lscatfish/Embodied-Intelligence/issues/680)
- **同一功能禁止重复实现（强制）**：全仓库只允许一处实现，发现重复合并到一处。四类典型违规：跨模块工具函数复制、测试 fake 复刻生产数学、同一结果重复计算、同一状态多处拆装
- **修改不得破坏已有业务逻辑**：改动优先新增方法/类；必须改已有方法时对外签名与语义不变，既有测试全部通过；已测试通过的模块非必要不重构
- **禁止在事件循环中调用阻塞 I/O**：socket/HTTP/子进程必须 `await`；同步 CPU 密集（如 TTS 合成）放 `run_in_executor`
- **`hardware_refs/` 纪律**：旧版实现参考资料，勿修改；其中 `aubo_dev/` 已 gitignore，禁止参考
- **网络服务对标交换机**：与硬件通信优先有线网卡 IP；自动获取本机 IP 时选择顺序：有线（以太网/eth*）→ 无线（WLAN/wlan*），过滤虚拟/VPN/回环；用户可手动覆盖
- **更改提交**：禁止一次提交所有变更；agent 功能基于 building、simulator 功能基于 sim 开新分支，PR 合入对应分支；PR 测试通过后关联 issue 全部链接 + 加 `completed` 标签（强制），issue 不关闭，合入 main 时关闭
- **测试纪律**：分层模型（L0~L3，同一生产数学只锁一层）、断言只走公开接口（禁 `._` 私有）、测试与数据同生共死（数据集退役即删测试不留 skip）、共享替身收敛 testkit（fake 只伪造 I/O）；细则见 [tests/AGENTS.md](tests/AGENTS.md)「核心纪律」与 [常开指导 #689](https://github.com/lscatfish/Embodied-Intelligence/issues/689)。单测试目标 <5s（硬上限 220s）；asyncio 服务端模拟避免无界 `reader.read()` + `wait_closed()`；脆弱测试可修但不得降低断言敏感度

## 安全规则（严格执行）

- **禁止过多兜底机制**：不要写层层 fallback/try-except 嵌套，错误该抛就抛、该停就停
- **前后端通信必须严格对应**：API 路径、字段名、事件名前后端一致，改了后端必须同步前端
- **代码与文档同步（强制）**：新增/删除/重命名顶层目录或 `src` 模块 → 更新根 AGENTS.md 速查表/模块表；改变模块文件结构/接口/端口/配置项 → 更新该模块 AGENTS.md；前后端 API/事件名变化 → 更新 gui/AGENTS.md。找不到条目先补再改
- **测试与模块同生共死（强制）**：删除/退役生产模块、兼容层、配置模板时，专属测试同 commit 删除；替换实现时，锁旧实现内部细节的测试一并迁移或删除
- **少兼容（强制）**：兼容/迁移必须声明删除时限；到期兼容代码与其测试一起删除；删完派子代理全仓扫描相似残留，每个问题开 issue
- **发现 bug 或文档不兼容：开 issue**

## 开发日志

每次开发会话（只有修改了代码才需要写）在 `docs/devlog/<YYYY-MM>/` 下按 `YYYY-MM-DD-<主题>.md` 创建或追加日志：

- 新增/变更的功能点
- 测试结果（通过/失败/跳过）
- 遗留问题或下一步计划

> 开发日志是交付物的一部分，不得省略。

## 目录结构

### 根目录速查

| 目录 | 作用 |
| ------ | ------ |
| `src/` | 源码：`src/embodied_agent/`（Agent 主控）、`src/simulator/`（仿真世界）、`src/robot_protocol/`（中立协议底座） |
| `tests/` | 测试单树，按 src 三大顶层包分块 |
| `tools/` | 独立辅助工具包，见 [tools/AGENTS.md](tools/AGENTS.md) 与 [README](tools/README.md) |
| `.githooks/` | 随仓库提交的 git hooks：`post-checkout`（LFS 集成 + worktree 自动建代码图谱索引）、`pre-push`（LFS 集成）、`worktree-remove.sh`（删树并清理索引，建议 alias `git wrm <路径>`） |
| `assets/` | 预合成语音素材（`speech/*.wav`） |
| `backup_plans/` | 未启用的备选实现（"盒子本地推理"旧方案），仅主线无法运行时考虑 |
| `runtime_config/` | 统一现场配置包：清单、点位、观测站位（#550）、动作分配、颜色档案、全局相机模型（#590）、放置校正样本与证据；启动时缺失项自动补默认并警告、损坏项校验抛错（#629）；配置项 = 可插拔描述符 `RuntimeConfigItem`（#813） |
| `simulator.yaml` | 仿真器工具头安装参数（相机偏移/倾角/畸变系数、吸盘下垂/倾角/静止长度，ADR 0018 + #504）、`lighting:` 环境光档预设 id（#795）、`materials:` 材质激活名（#742/#752）；仅仿真器消费，与真机 `.env` 零关系，缺失取内置默认 |
| `simulator_materials/` | 仿真材质档案（glTF metallic-roughness JSON），JS 经 `/materials/` 静态路由消费（目录即档案唯一数据源） |
| `data/` | 运行时业务数据：证据、图池、拍照图片、日志；仿真布局存档 sim_layouts/（#507）；已 gitignore |
| `deploy/` | 部署到 EAI_BOX 的 Linux 包：`linux/bridge_dist/`（音频桥接）+ `linux/speech_dist/`（盒子端推理）+ `remote_deploy.py`（一键 SSH 部署）；改 `speech/` 必须同步对应部署包 |
| `docs/` | 文档：`design/`、`devlog/`（按月归档）、`agents/`、`adr/`、协议/环境/调试指南；`THIRD_PARTY_LICENSES.md` 第三方许可清单（改 LICENSE 或增删依赖须同步） |
| `hardware_refs/` | 参考资料（`aubo_dev/` 已 gitignore 且禁止参考） |
| `speech_models/` | 语音模型文件：`asr/`（sherpa-onnx）、`tts/`（piper）、`speech_resources/`（silero VAD + Azure 唤醒表）；已 gitignore |
| `kws/` | sherpa-onnx KWS 唤醒模型与脚本，模型/样本 gitignore |
| `赛事文件/` | 比赛任务书、AUBO 手册、VisionMaster 帮助文档；已 gitignore |

### tests/

按 src 三大顶层包分块：`embodied_agent/`（按功能模块分子目录）、`simulator/`、`robot_protocol/`；运行 `uv run pytest tests/ -v`。约定与运行方式见 [tests/AGENTS.md](tests/AGENTS.md)

### tools/

每个工具独立成包（包名即工具名）。地图与铁律见 [tools/AGENTS.md](tools/AGENTS.md)，用法见各工具 README（组织方式见 [tools/README.md](tools/README.md)）。

冒烟服务（离线联调替身）由 CLI `debug vm` 经 `importlib` 动态加载 `tools/*/main.py` 启动（`src/` 对 `tools/` 的唯一例外）；冒烟服务不 import `src/`，测试经 `sys.path.insert` 直接 import。

## 补充说明

- 可在子目录放置 `AGENTS.md` 提供模块级指导（自动加载）
- `AGENTS.local.md` 存放个人本地配置（不提交版本控制）

## Issue tracker

Issues 追踪在 GitHub Issues（lscatfish/Embodied-Intelligence），用 `gh` CLI。详见 `docs/agents/issue-tracker.md`，标签体系见 `docs/agents/triage-labels.md`（needs-triage / needs-info / ready-for-agent / ready-for-human / wontfix）。

- (强制) PR 测试通过并合入 `building`/`sim` → 关联 issue 全部链接 + 加 `completed`；issue **不关闭**，合入 `main` 时关闭
- **建票即挂对应里程碑**，无对应的就不挂
- 方案与决策必须落到 issue 评论（会话里达成共识不落档 = 未决）；扫描/方案/技术决策进子票，母票只回写一行结论
- 常开票（`standing-guidance`）：body 即唯一状态源（直接编辑表格），评论只做一行通知；body 超一屏即拆子票/瘦身

### Domain docs

领域文档在 `docs/design/`，源码在 `src/embodied_agent/`。详见 `docs/agents/domain.md`