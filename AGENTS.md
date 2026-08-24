# AGENTS.md

## 语言与风格

- 所有输出、代码注释、commit message 使用简体中文。
- Ruff 配置：target py313，lint select E/F/I/N/W；lint ignore 含 `E501`（行长不设限，长行交给评审把关）。

## 开发命令

> **强制规则：本项目只能使用 `uv` 管理 Python 环境和依赖。**
> 禁止使用 `pip install`、`conda`、`virtualenv`、`poetry` 等任何其他包管理器。
> 所有 Python 命令必须通过 `uv run` 执行，不得直接调用系统 Python 或手动激活 venv 后裸跑。

> **⚠️ 禁止裸跑 `uv sync`（不带 `--extra`）。** uv 是声明式的，裸 `uv sync` 会把
> `speech`/`dev` 可选依赖（uvicorn、onnxruntime-gpu、sherpa-onnx 等）当作不在同步目标里而**卸载**，
> 导致 `serve` 报 `No module named 'uvicorn'`、speech 测试因 onnxruntime 缺失而崩。
> **新增依赖后也必须带全 extras 重新同步**：`uv sync --extra speech --extra dev --extra vision --extra webgl`。
> 若不慎裁掉，用 `uv sync --extra speech --extra dev --extra vision --extra webgl` 恢复；onnxruntime 版本错配时加 `--reinstall-package onnxruntime-gpu`。

```bash
# 安装依赖（唯一方式）
uv sync --extra speech --extra dev --extra vision --extra webgl

# Lint(先做)
uv run ruff check src/ tests/

# 格式化(先做)
uv run ruff format src/ tests/

# 运行 CLI
uv run embodied-agent --help

# 运行测试（只有修改代码才运行测试，格式化之后）
uv run pytest tests/ -v

# 启用随仓库提交的 git hooks（新环境 clone 后执行一次；LFS 段维护以 .githooks/ 为准，勿再依赖 git lfs install）
git config core.hooksPath .githooks

# 工具命令见各工具 README，地图见 tools/AGENTS.md
```

## 架构概览

> **⚠️ 坐标系与角度约定**：所有涉及坐标、角度、旋转的代码必须遵循
> [`docs/design/coordinate-system.md`](docs/design/coordinate-system.md)。
> 该文档定义了机器人基坐标系、图像坐标系、世界坐标系的轴向/正方向/角度符号/转换链路。

**异步架构（asyncio 原生）+ 服务对象/任务对象 OOP**：

PC 主控通过 TCP/WebSocket 连接所有外设模块：

| 链路 | 端口 | 协议 | 角色 |
| ------ | ------ | ------ | ------ |
| AUBO 机械臂 ↔ PC | 8888 | LF 分隔 ASCII | 臂=服务端, PC=客户端 |
| PC ↔ VisionMaster | 8000 | CRLF 分隔 ASCII | PC=客户端, VM=服务端 |
| EAI_BOX ↔ PC | 8765 | WebSocket (JSON+PCM) | PC 端推理：盒子=客户端, PC=FastAPI 服务端 |
| PC ↔ EAI_BOX | 8765 | HTTP/WS 语音服务 | 盒子端推理：盒子=服务端（推理在盒子 CPU）, PC=客户端 |
| EAI_BOX → PC 日志 | 8081 | WebSocket (JSONL) | 盒子推送，PC 落盘 |

代码分层（调整任务流程只改任务对象，加功能给服务对象加方法）。

> **⚠️【强制】模块文档先行**：进入任何模块目录改动代码前，必须先读该目录的 `AGENTS.md`。
> 源码总入口与顶层文件地图见 [`src/embodied_agent/AGENTS.md`](src/embodied_agent/AGENTS.md)。

| 模块 | 一句话定位 | 文档 |
| ------ | ------ | ------ |
| `src/embodied_agent/` 顶层文件 | cli/config/health/net 等公共骨架（net 收编 HTTP 语音服务端点值对象 `SpeechEndpoints`，issue #815；health 探活描述符注册表化，issue #814） | [AGENTS.md](src/embodied_agent/AGENTS.md) |
| `src/robot_protocol/` | 中立协议底座包：Agent 与 Simulator 共同依赖的线路协议原语（`RobotPose`、四元数/RPY/旋转矩阵姿态数学、`SpeedGear` 五挡速度表、AUBO-i5 工作半径常量 `limits.py`），及依赖下沉的共享数学/词汇表（六色 ZH↔EN `colors`、constellation 键公式 `workspace_keys`、yaw 折叠/框角圆均值 `placement_math`、放置校正施加数学 `compensation_math`、生产航点名 `waypoint_names`，issue #678/#679），纯值/纯数学/常量、无 I/O（ADR 0017） | — |
| `src/simulator/` | 仿真世界模型与坐标骨架（顶层按领域子包组织：config/world/render/motion/net/store，sim 分支；详见其 AGENTS.md） | [AGENTS.md](src/simulator/AGENTS.md) |
| `agent/` | 薄状态机编排 + 任务对象（事件 → judge_intent → 任务对象 → 可取消 Task） | [agent/AGENTS.md](src/embodied_agent/agent/AGENTS.md) |
| `robot/` | 机械臂 async TCP 客户端与抓放服务、位姿合成 | [robot/AGENTS.md](src/embodied_agent/robot/AGENTS.md) |
| `vision/` | VM/OpenCV 双后端检测服务（基坐标绝对坐标输出） | [vision/AGENTS.md](src/embodied_agent/vision/AGENTS.md) |
| `camera/` | 全局相机模型：数学内核（多高度标定/畸变自标定/任意位姿解算）与存档生命周期（单文件持久化 + 指纹 + 热更新订阅），vision 与 calibration 的共同下游（issue #717） | [camera/AGENTS.md](src/embodied_agent/camera/AGENTS.md) |
| `calibration/` | 标定数学与会话编排（放置校正/补偿/板位姿/垂直度/单应） | [calibration/AGENTS.md](src/embodied_agent/calibration/AGENTS.md) |
| `motion/` | 运动动作目录、配置快照与流程语义（flows） | [motion/AGENTS.md](src/embodied_agent/motion/AGENTS.md) |
| `speech/` | 语音双模式全链路（PC 端/盒子端推理） | [speech/AGENTS.md](src/embodied_agent/speech/AGENTS.md) |
| `gui/` | Web GUI：FastAPI + Socket.IO + Vue 3 前端 | [gui/AGENTS.md](src/embodied_agent/gui/AGENTS.md) |

- 语音推理位置双模式（ADR 0008）与盒子端部署包：见 [`speech/AGENTS.md`](src/embodied_agent/speech/AGENTS.md) 与 [`deploy/AGENTS.md`](deploy/AGENTS.md)。
- 源码在 `src/embodied_agent/`，hatchling 构建，入口 `embodied_agent:cli`（Click）。

## 重要约束

- **⚠️【强制】`src/` 与 `tools/` 依赖方向**：`src/` 禁止静态 import `tools/`；`tools/` 可复用 `src/` 公共能力，但不得在 `src/` 中创建/修改文件或要求为其新增接口。例外与细则见 [tools/AGENTS.md](tools/AGENTS.md) 铁律
- **面向对象范式（强制）**：业务封装为服务对象/任务对象。服务对象暴露高阶方法（如 `robot.pick_at(pose)`、`vision.find_block(color, pose)`），任务对象编排各服务对象；新增功能 = 给服务对象加方法 / 加任务对象，不在路由/CLI 里堆过程式逻辑
- **插拔式模块化（大方向，里程碑「插拔式模块化架构」）**：所有模块向插拔式演进——能力原子化（如"光心归中"独立成件，标定/任务流程/学习复检共用，单一实现）、流程编排动作序列化（标定大模块 = 可插拔动作序列，步骤可增删替换）、算法开关化（如相机畸变校正运行时可启停、存档可启用/放弃）、运动控制统一模块化（#667，按模块 ID 互斥激活）。技术方案与分期见 [`docs/design/pluggable-architecture.md`](docs/design/pluggable-architecture.md)；**设计规范（Agent 侧全部代码的目标态准绳）见 [`docs/design/11-pluggable-module-spec.md`](docs/design/11-pluggable-module-spec.md)，新模块设计前必读，其第 7 节验收清单是 code-review 的 Standards 基线；常开指导票 #680（各期迁移验收锚点追踪，AI 施工前先读）**；新模块从第一天起按插拔边界设计，旧模块按里程碑分期迁移，不做一次性大重构
- **同一功能禁止重复实现（强制）**：一个功能全仓库只允许一处实现，调用方一律复用；发现重复时合并到一处，不是再抄一份保持同步。四类典型违规：跨模块工具函数复制（提共享模块）、测试 fake 复刻生产数学（细则见 [tests/AGENTS.md](tests/AGENTS.md)）、同一结果重复计算（一份数据只解算一次）、同一状态多处拆装（给状态一个 dataclass/值对象类型）
- **修改不得破坏已有业务逻辑**：改动优先新增方法/新增类；必须改已有方法时对外签名与语义不变，既有测试全部通过。已测试通过的模块非必要不重构
- **禁止在事件循环中调用阻塞 I/O**：所有 socket/HTTP/子进程调用必须 `await`；新增耗时操作一律 async。同步 CPU 密集（如 TTS 合成）放 `run_in_executor`
- **`hardware_refs/` 纪律**：该目录是旧版实现参考资料，不要修改；其中 `aubo_dev/` 已 gitignore，禁止参考
- **所有的网络服务都要对标交换机**：PC 与 AUBO 机械臂、VisionMaster、EAI_BOX 等硬件通信时，优先使用有线以太网/交换机所在网卡的 IP。自动获取本机 IP 时，必须优先选择有线接口（如 `以太网`、`Ethernet`、`eth*`），其次才是无线（`WLAN`、`Wi-Fi`、`wlan*`），并过滤掉虚拟/VPN/回环地址。最终用户仍可手动覆盖
- **更改提交**：禁止一次提交所有变更；agent功能的开发基于building开新分支完成，最后提交pr到building分支；simulator功能的开发基于sim开新分支完成，最后提交pr到sim分支；开启pr，如果通过有相关issue，请全部链接到pr；如果测试通过，开启pr时给关联issue加completed标签（强制），issue可以不关闭，合入main时关闭
- **测试纪律**：**测试规范主体见 [`tests/AGENTS.md`](tests/AGENTS.md)「核心纪律」——分层模型（L0~L3，同一生产数学只锁一层）、断言只走公开接口（禁 `._` 私有）、测试与数据同生共死（数据集退役即删测试不留 skip）、共享替身收敛 testkit（fake 只伪造 I/O）；常开指导票 #689**。单测试目标 <5s（硬上限 220s）；asyncio 服务端模拟避免无界 `reader.read()` + `wait_closed()`。改测试前先写最小复现验证业务代码，不要连续改测试。可本地构造的数据补环境创建环节、不加 skip；环境在线性（LM Studio/模型文件/CI 无 GPU）允许 skipif 但须登记；脆性测试可修但不得降低断言敏感度
- **开发**：agent的最新稳定代码在building分支中，simulator的最新稳定代码在sim分支中，开发请进入对应分支开启新分支

## 安全规则（严格执行）

- **禁止过多兜底机制**：不要写层层 fallback/try-except 嵌套。错误该抛就抛，该停就停。过度兜底会掩盖真实问题
- **前后端通信必须严格对应**：API 路径、字段名、事件名必须前后端一致，改了后端必须同步前端
- **代码与文档同步（强制）**：改动涉及以下情况时，必须同 commit 更新对应文档——新增/删除/重命名顶层目录或 `src` 模块（更新根 `AGENTS.md` 根目录速查表/模块导航表）；改变某模块的文件结构、接口、端口、配置项（更新该模块的 `AGENTS.md`）；前后端 API/事件名变化（更新 `gui/AGENTS.md` 对应表）。文档找不到对应条目时先补再改
- **测试与模块同生共死（强制）**：删除/退役生产模块、兼容层、配置模板时，其专属测试必须同 commit 删除；替换模块实现时，锁旧实现内部细节的测试一并迁移或删除，不留孤儿测试
- **少兼容（强制）**：版本兼容/迁移，必须声明删除时限；迁移期结束后兼容代码与其测试一起删除；删完派子代理全仓扫描相似残留，每个问题开 issue
- **工作过程中发现的bug，文档不兼容**：开issue

## 开发日志

每次开发会话（只有修改了代码才需要写）须在 `docs/devlog/<YYYY-MM>/` 下创建或追加日志文件（按月份归入对应子目录，如 `2026-08/`），命名格式：`YYYY-MM-DD-<主题>.md`

日志内容至少包含：

- 新增/变更的功能点
- 测试结果（通过/失败/跳过）
- 遗留问题或下一步计划

> 开发日志是项目交付物的一部分，不得省略。

## 目录结构约定

### 根目录速查

| 目录 | 作用 | 备注 |
| ------ | ------ | ------ |
| `src/` | 源码：`src/embodied_agent/`（Agent 主控）、`src/simulator/`（仿真世界）、`src/robot_protocol/`（中立协议底座），见"架构概览" | — |
| `tests/` | 测试单树，按 src 三大顶层包分块（embodied_agent / simulator / robot_protocol） | 见下文 tests/ 小节 |
| `tools/` | 独立辅助工具包（VM 冒烟服务等） | 见下文 tools/ 小节；`src/` 禁静态 import `tools/`，`tools/` 可复用 `src/` 公共能力 |
| `.githooks/` | 随仓库提交的 git hooks：`post-checkout`（LFS 集成 + 新建 worktree 自动 `codebase-memory-mcp cli index_repository` 建代码图谱索引）、`pre-push`（LFS 集成）；`worktree-remove.sh`（删 worktree 并同步清理 codebase-memory-mcp 索引，建议 alias `git wrm`：`git config alias.wrm '!bash "$(git rev-parse --show-toplevel)/.githooks/worktree-remove.sh"'`） | 启用命令见「开发命令」；`--no-checkout` 建 worktree 不触发；codebase-memory-mcp 未安装时自动跳过，不影响 worktree 创建 |
| `assets/` | 预合成语音素材（`speech/*.wav`：唤醒应答"我在"、任务开始/完成播报等） | — |
| `backup_plans/` | 未启用的备选实现（"盒子本地推理"旧方案，详见其 README） | 不参与主线构建/引用/CI，仅主线无法运行时考虑 |
| `runtime_config/` | 统一现场配置包：清单、点位、观测站位配置（`observation_stations.json`，issue #550）、运动动作分配、颜色档案、全局相机模型（`calibration/camera_model.json`，#590）、放置校正样本与证据 | 运行时生成；启动时缺失项自动补默认并警告、损坏项校验抛错（#629）；**配置项 = 可插拔描述符（`RuntimeConfigItem`）**，各 owner 模块导出、组合根 `cli.runtime_config_items()` 装配（#813） |
| `simulator.yaml` | 仿真器工具头安装参数（相机偏移/倾角/镜头畸变系数（支持面板实时调参，#795）、吸盘下垂/倾角/静止长度，ADR 0018 + issue #504；`lighting:` 环境光档预设 id（双光源模型 #795，只作启动初值；腕部光由 DO_00 协议独占，无 yaml 入口）/ `materials:` 材质激活名只作启动初值，#747/#742） | 仅仿真器消费，与真机 `.env` 零关系；缺失时取内置默认 |
| `simulator_materials/` | 仿真材质档案（glTF metallic-roughness JSON：桌面三档 喷漆钢板/白纸/反光面 + 托盘一档 A4 纸，`simulator.yaml` `materials:` 节写激活名，issue #742/#752 PR-3） | 入库；JS 经 `/materials/` 静态路由消费（目录即档案唯一数据源） |
| `data/` | 运行时业务数据：证据（evidence）、图池（image_pool）、拍照图片（images/real）、日志（logs） | 已 gitignore，运行时生成；仿真布局存档（sim_layouts/，issue #507） |
| `deploy/` | 部署到 EAI_BOX 的 Linux 包：`linux/bridge_dist/`（自包含音频桥接，PC 端推理）+ `linux/speech_dist/`（盒子端推理语音服务，模型部署到盒子 ~/MyProj/speech_models）+ `remote_deploy.py`（一键 SSH 部署，`--package` 选目标） | 改 `speech/` 相关源码必须同步对应部署包 |
| `docs/` | 文档：`design/` 设计文档、`devlog/` 开发日志（按月份子目录归档）、`agents/` agent 指南、`adr/` 架构决策记录、协议/环境/调试指南；`THIRD_PARTY_LICENSES.md` 第三方许可清单（依赖/模型/素材许可与分发边界，改 LICENSE 或增删依赖须同步） | — |
| `hardware_refs/` | 参考资料：`aubo_dev/` 已 gitignore 且禁止参考/修改 | 纪律见"重要约束" |
| `speech_models/` | 语音模型文件：`asr/`（sherpa-onnx）、`tts/`（piper 中/英文）、`speech_resources/`（silero VAD + Azure 唤醒表） | 已 gitignore |
| `kws/` | sherpa-onnx KWS 唤醒模型、评估与实时录音演示脚本（产品唤醒引擎 kws 的模型目录）；模型文件与评估样本 `train_data/` 均 gitignore，脚本入库 | 模型来源：k2-fsa/sherpa-onnx kws-models（WenetSpeech 中文），见 speech/AGENTS.md |
| `赛事文件/` | 比赛任务书、AUBO 用户手册/脚本接口、VisionMaster 帮助文档 | 已 gitignore |

### tests/

按 src 三大顶层包分块：`embodied_agent/`（内部按功能模块分子目录）、`simulator/`、`robot_protocol/`；运行 `uv run pytest tests/ -v`。子目录地图、约定与运行方式见 [tests/AGENTS.md](tests/AGENTS.md)

### tools/

每个工具独立成包（包名即工具名）。工具清单地图、铁律与冒烟服务角色见 [tools/AGENTS.md](tools/AGENTS.md)，用法细节看各工具自身 README（组织方式见 [tools/README.md](tools/README.md)）

冒烟服务（离线联调替身）由 CLI `debug vm` 经 `importlib` 动态加载 `tools/*/main.py` 启动——该动态加载是 `src/` 对 `tools/` 的唯一例外；冒烟服务不 import `src/` 任何模块，测试经 `sys.path.insert` 直接 import

## 补充说明

- 可在子目录放置 `AGENTS.md` 提供模块级指导（自动加载）
- `AGENTS.local.md` 存放个人本地配置（不提交版本控制）

## Agent skills

### Issue tracker

Issues 追踪在 GitHub Issues（lscatfish/Embodied-Intelligence），使用 `gh` CLI 操作。详见 `docs/agents/issue-tracker.md`

### Triage labels

使用默认五标签（needs-triage / needs-info / ready-for-agent / ready-for-human / wontfix）。详见 `docs/agents/triage-labels.md`

### Issue 生命周期

- PR 测试通过并合入 `building`/`sim` → 关联 issue 全部链接 + 加 `completed`；issue **不关闭**，合入 `main` 时关闭
- **建票即挂对应里程碑**，无对应的就不要挂
- 方案与决策必须落到 issue 评论（会话里达成共识不落档 = 未决）；扫描/方案/技术决策进子票，母票只回写一行结论
- 常开票（`standing-guidance`）：body 即唯一状态源（直接编辑表格），评论只做一行通知；body 超一屏即拆子票/瘦身
- 细则见 `docs/agents/issue-tracker.md` 与 `docs/agents/triage-labels.md`

### Domain docs

单上下文布局：领域文档在 `docs/design/`，源码在 `src/embodied_agent/`。详见 `docs/agents/domain.md`
