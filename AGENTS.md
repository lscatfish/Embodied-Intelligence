# AGENTS.md

## 语言与风格

- **AGENTS.md 内容不叙事，只讲规则**：正文只保留可直接执行的约束/要求，不写背景介绍、过程叙述、历史缘由；确有需要展开的内容放 `docs/` 对应文档并留链接
- 所有输出、代码注释、commit message 使用简体中文。
- Ruff 配置：target py313，lint select E/F/I/N/W，ignore 含 E501（长行交评审把关）；格式由 `ruff format` 统一。

## 开发命令

> **强制规则：本项目只能使用 `uv` 管理 Python 环境和依赖。**禁止 `pip install`、`conda`、`virtualenv`、`poetry` 等任何其他包管理器；所有 Python 命令必须 `uv run` 执行。

> **⚠️ 禁止裸跑 `uv sync`（不带 `--extra`）**：会卸载全部可选依赖（`speech`/`dev`/`vision`/`webgl`/`optix`）。onnxruntime 版本错配时加 `--reinstall-package onnxruntime-gpu`。

```bash
# 安装依赖（唯一方式）  **必须带全 extras 同步**；误裁后同命令恢复
uv sync --extra speech --extra dev --extra vision --extra webgl --extra optix

# 格式化（先做）
uv run ruff check src/ tests/ --fix
uv run ruff format src/ tests/

# 运行 Agent CLI
uv run embodied-agent --help

# 运行仿真器 CLI
uv run embodied-sim --help

# 运行测试（先格式化，只改代码时跑）
uv run pytest tests/ -v

# 本地只跑受影响测试（首次全量并记录基线到 .testmondata；此后改码自动选测；CI 全量兜底）
uv run pytest --testmon

# 跑测试必须留档完整输出（防重复跑）：tee 到当月 devlog 测试留档目录（.md 后缀，.log 被 gitignore），报告/后续会话引用该档
uv run pytest tests/embodied_agent/<模块>/ -q 2>&1 | tee docs/devlog/<YYYY-MM>/test-runs/<主题>.md

# 启用随仓库 git hooks（新环境 clone 后执行一次；LFS 段维护以 .githooks/ 为准，勿再依赖 git lfs install）
git config core.hooksPath .githooks
# Windows 检出符号链接前置（Linux/macOS 默认无需）：先开 Windows 开发者模式再执行下面两步；
# post-checkout/post-merge 钩子会自动重建被物化为指针文件的符号链接，其余 120000 条目由钩子覆盖
git config core.symlinks true
git checkout -- CLAUDE.md .claude/skills
```

## 架构

> **⚠️坐标系与角度约定（强制）**：所有坐标、角度、旋转代码遵循
> [`docs/design/coordinate-system.md`](docs/design/coordinate-system.md)（基/图像/世界坐标系轴向、角度符号、转换链路）。

> **【强制】模块文档先行**：进入任何模块目录改代码前，必须先读该目录的 `AGENTS.md`——各模块/包的定位、文件地图与关键约定均以各自目录下的 `AGENTS.md` 为准。

源码三大顶层包：`src/embodied_agent/`（Agent 主控）、`src/simulator/`（仿真世界）、`src/robot_protocol/`（中立协议底座）。hatchling 构建，CLI 入口 `embodied_agent:cli`（`embodied-agent`，Click）与 `simulator.cli:main`（`embodied-sim`）。Agent 与 simulator 的最新稳定代码统一在 final 分支；**building 分支自 2026-09-06 起紧急冻结**（历史保留、停止新开发，存量变更按需摘取到 final）；**sim 分支自 2026-09-02 起停用冻结**（历史保留、不再开发），所有开发（含仿真）一律基于 final 开新分支。

模块/包文档索引：`src/` 三大顶层包见 [`src/AGENTS.md`](src/AGENTS.md)；Agent 子模块（agent/ai/robot/vision/camera/calibration/motion/speech/gui/debug/net）索引见 [`src/embodied_agent/AGENTS.md`](src/embodied_agent/AGENTS.md)。

## 重要约束

- **⚠️ `src/` 与 `tools/` 依赖方向（强制）**：`src/` 禁止静态 import `tools/`；`tools/` 可复用 `src/` 公共能力，但不得创建/修改 `src/` 文件或要求新增接口。细则见 [tools/AGENTS.md](tools/AGENTS.md)
- **面向对象范式（强制）**：业务封装为服务对象/任务对象，新功能 = 加方法/加任务对象，不在路由/CLI 堆过程式逻辑
- **插拔式模块化（强制方向）**：能力原子化、流程编排动作序列化、算法开关化、运动控制模块化；新模块从第一天起按插拔边界设计，旧模块按里程碑分期迁移，不做一次性大重构。设计规范与验收清单见 [`docs/design/11-pluggable-module-spec.md`](docs/design/11-pluggable-module-spec.md)（新模块设计前必读）；落地追踪锚点 [常开指导 #680](https://github.com/lscatfish/Embodied-Intelligence/issues/680)
- **同一功能禁止重复实现（强制）**：全仓库只允许一处实现，发现重复合并到一处。四类典型违规：跨模块工具函数复制、测试 fake 复刻生产数学、同一结果重复计算、同一状态多处拆装
- **修改不得破坏已有业务逻辑**：改动优先新增方法/类；必须改已有方法时对外签名与语义不变，既有测试全部通过；已测试通过的模块非必要不重构
- **禁止在事件循环中调用阻塞 I/O**：socket/HTTP/子进程必须 `await`；同步 CPU 密集（如 TTS 合成）放 `run_in_executor`
- **网络服务对标交换机**：与硬件通信优先有线网卡 IP；自动获取本机 IP 时选择顺序：有线（以太网/eth*）→ 无线（WLAN/wlan*），过滤虚拟/VPN/回环；用户可手动覆盖
- **更改提交**：禁止一次提交大量变更；所有功能统一基于 final 开新分支，PR 合入 final；向`final`开启pr时，立即关联 issue 全部链接，为关联 issue 加 `completed`；issue 关闭不强制，合入 `main` 必须关闭
- **合并 main 必须用户在场（强制，2026-09-30 用户裁决）**：**任何 PR（含 final→main、含用户事前口头授权过的）在用户不在场/无人值守会话中一律禁止代理自主合并**；「先斩后奏」式合并视为违规。业务代码 PR 合入任何目标分支前必须经用户过目；无人值守会话只能做到「本地验证 + 开 PR + 停在等检查」，合并动作留给用户
- **测试纪律**：分层模型（L0~L3，同一生产数学只锁一层）、断言只走公开接口（禁 `._` 私有）、测试与数据同生共死（数据集退役即删测试不留 skip）、共享替身收敛 testkit（fake 只伪造 I/O）；细则见 [tests/AGENTS.md](tests/AGENTS.md)「核心纪律」与 [常开指导 #689](https://github.com/lscatfish/Embodied-Intelligence/issues/689)。单测试目标 <5s（硬上限 220s，pyproject `timeout = 220`）；asyncio 服务端模拟避免无界 `reader.read()` + `wait_closed()`；脆弱测试可修但不得降低断言敏感度
- **测试输出必须留档（强制，本地临时档不入库）**：凡跑测试，**一次跑、全量输出原样落档**（命令 + pytest/node 全部输出 + 结论）写入 `docs/devlog/<当月>/test-runs/<主题>.md`——该目录已 gitignore，属本地临时定位档，**不入库、不随代码 commit**；报告只给「留档路径 + 一行摘要」。**定位失败时从留档文件里检索断言/栈（grep 读档），禁止为看报错重跑测试**——同一会话内未改代码重跑同一测试集即为违规；后续会话/子代理验证读档优先于重跑

## 安全规则（严格执行）

- **禁止过多兜底机制**：不要写层层 fallback/try-except 嵌套，错误该抛就抛、该停就停
- **前后端通信必须严格对应**：API 路径、字段名、事件名前后端一致，改了后端必须同步前端
- **代码与文档同步（强制）**：新增/删除/重命名顶层目录或 `src` 模块 → 更新根 AGENTS.md 速查表与 [`src/AGENTS.md`](src/AGENTS.md) 包索引/`src/embodied_agent/AGENTS.md` 子模块索引；改变模块文件结构/接口/端口/配置项 → 更新该模块 AGENTS.md；前后端 API/事件名变化 → 更新 `src/embodied_agent/gui/AGENTS.md`。找不到条目先补再改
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
| `src/` | 源码：`src/embodied_agent/`（Agent 主控）、`src/simulator/`（仿真世界）、`src/robot_protocol/`（中立协议底座）；包索引见 [src/AGENTS.md](src/AGENTS.md) |
| `tests/` | 测试树，按 src 三大顶层包分块：`embodied_agent/`（按功能模块分子目录）、`simulator/`、`robot_protocol/`；运行 `uv run pytest tests/ -v`。约定与运行方式见 [tests/AGENTS.md](tests/AGENTS.md) |
| `tools/` | 独立辅助工具包，见 [tools/AGENTS.md](tools/AGENTS.md) 与 [README](tools/README.md) |
| `native/` | OptiX/CUDA 生产渲染 sidecar wheel（`simulator_optix/`，#924/ADR 0025；extra `optix` + uv 路径源接入，普通 sync 不构建），见 [native/AGENTS.md](native/AGENTS.md) |
| `.githooks/` | 随仓库提交的 git hooks：`post-checkout`（LFS 集成 + 符号链接自动重建 + 新建 worktree 自动同步 uv 环境（全 extras，`--frozen`；native 构建失败自动回退去 optix））、`post-merge`（符号链接自动重建）、`pre-push`（LFS 集成）；符号链接重建逻辑共用 `symlink-repair.sh` |
| `.github/` | CI 工作流（`ci.yml`、`warm-cache.yml`）与 PR 模板，只有main、building和final分支有pr的ci |
| `assets/` | 预合成语音素材（`speech/*.wav`） |
| `backup_plans/` | 未启用的备选实现（"盒子本地推理"旧方案），仅主线无法运行时考虑 |
| `simulator.yaml` | 仿真器配置：工具头安装参数（`camera:` 偏移/倾角/畸变系数、`suction:` 下垂/倾角/静止长度，ADR 0018）、`collision:` 碰撞钳制阈值、`lighting:` 光照完整定义（预设表/腕部光/阴影/PT 参数唯一真相源，ADR 0025）、`render:` 渲染后端（backend/webgl/optix）；仅仿真器消费，与真机 `.env` 零关系，缺失取内置默认 |
| `simulator_materials/` | 仿真材质档案（glTF metallic-roughness JSON），JS 经 `/materials/` 静态路由消费（目录即档案唯一数据源） |
| `deploy/` | 部署到 EAI_BOX 的 Linux 包：`linux/bridge_dist/`（音频桥接）+ `linux/speech_dist/`（盒子端推理）+ `remote_deploy.py`（一键 SSH 部署）；改 `speech/` 必须同步对应部署包 |
| `docs/` | 文档库：`design/`（领域文档）、`devlog/`（按月归档）、`adr/`、`agents/`、`calibration/`（标定指南）、`research/`（调研与实测记录）、`archive/`（冻结归档）；导航见 [docs/AGENTS.md](docs/AGENTS.md)；`THIRD_PARTY_LICENSES.md` 第三方许可清单（改 LICENSE 或增删依赖须同步） |
| [`docs/2026年中国大学生机械工程创新创意大赛具身智能精密装配赛赛题任务书.md`](docs/2026年中国大学生机械工程创新创意大赛具身智能精密装配赛赛题任务书.md) | 官方赛题任务书文本版（赛事业务目标/规则权威来源；配图在 `docs/assets/taskbook/`；原始 PDF 在本机 `赛事文件/`，不入库） |
| [`docs/2026年中国大学生机械工程创新创意大赛具身智能精密装配赛全国总决赛任务书说明.md`](docs/2026年中国大学生机械工程创新创意大赛具身智能精密装配赛全国总决赛任务书说明.md)（同名 .docx） | 全国总决赛任务书誊录与适配说明（自 building 移入）；「三/四」节为已确认适配终点与决策路线（#1806/#1810/#1816） |
| `kws/` | sherpa-onnx KWS 唤醒词关键词表；模型不入库（ModelScope 获取，`kws/sherpa-onnx-*/` gitignore），评测样本入库 `tests/embodied_agent/data/kws_samples/` |

## 补充说明

- 可在子目录放置 `AGENTS.md` 提供模块级指导
- `AGENTS.local.md` 存放个人本地配置（不提交版本控制）

## Issue tracker

Issues 追踪在 GitHub Issues（lscatfish/Embodied-Intelligence），用 `gh` CLI。详见 `docs/agents/issue-tracker.md`，标签体系见 `docs/agents/triage-labels.md`（needs-triage / needs-info / ready-for-agent / ready-for-human / wontfix）。

- **建票即挂对应里程碑**，无对应的就不挂
- 方案与决策必须落到 issue 评论（会话里达成共识不落档 = 未决）；扫描/方案/技术决策进子票，母票只回写一行结论
- 常开票（`standing-guidance`）：body 即唯一状态源（直接编辑表格），评论只做一行通知；body 超一屏即拆子票/瘦身

### Domain docs

领域文档在 `docs/design/`，源码在 `src/embodied_agent/`。详见 `docs/agents/domain.md`
