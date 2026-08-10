# AGENTS.md

This file provides guidance to the AI agent when working with code in this repository.

## 语言与风格

- 所有输出、代码注释、commit message 使用简体中文。
- Ruff 配置：target py313，lint select E/F/I/N/W；lint ignore 含 `E501`（行长不设限，issue #125 期间确定的仓级偏好，长行交给评审把关）。

## 开发命令

> **强制规则：本项目只能使用 `uv` 管理 Python 环境和依赖。**
> 禁止使用 `pip install`、`conda`、`virtualenv`、`poetry` 等任何其他包管理器。
> 所有 Python 命令必须通过 `uv run` 执行，不得直接调用系统 Python 或手动激活 venv 后裸跑。

> **⚠️ 禁止裸跑 `uv sync`（不带 `--extra`）。** uv 是声明式的，裸 `uv sync` 会把
> `speech`/`dev` 可选依赖（uvicorn、onnxruntime-gpu、sherpa-onnx 等）当作不在同步目标里而**卸载**，
> 导致 `serve` 报 `No module named 'uvicorn'`、speech 测试因 onnxruntime 缺失而崩。
> **新增依赖后也必须带全 extras 重新同步**：`uv sync --extra speech --extra dev`。
> 若不慎裁掉，用 `uv sync --extra speech --extra dev` 恢复；onnxruntime 版本错配时加 `--reinstall-package onnxruntime-gpu`。

```bash
# 安装依赖（唯一方式）
uv sync --extra speech --extra dev --extra vision

# 运行测试
uv run pytest tests/ -v

# Lint
uv run ruff check src/ tests/

# 格式化
uv run ruff format src/ tests/

# 运行 CLI
uv run embodied-agent --help

# 视觉误差自一致性测量（issue #255，issue #257 迁移至 tools/；现场调试用，需机械臂+VM 在线）
uv run python tools/vision_error/main.py measure [--waypoint source_area_obs] [--shape grid3x3] [--step-mm 25] [--ring-bounds 0.333,0.667] [--min-samples 5] [--output-root data/vision_error]

# 视觉误差离线重算（算法 A/B，对存盘会话重新解算出对比报告）
uv run python tools/vision_error/main.py recompute data/vision_error/<时间戳> [--algorithm minarect] [--ring-bounds 0.333,0.667] [--min-samples 5]
```

## 架构概览

> **⚠️ 坐标系与角度约定**：所有涉及坐标、角度、旋转的代码必须遵循
> [`docs/design/coordinate-system.md`](docs/design/coordinate-system.md)。
> 该文档定义了机器人基坐标系、图像坐标系、世界坐标系的轴向/正方向/角度符号/转换链路。

**异步架构（asyncio 原生）+ 服务对象/任务对象 OOP**（2026-07-24 重写，详见
`docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md`）：

PC 主控通过 TCP/WebSocket 连接所有外设模块：

| 链路 | 端口 | 协议 | 角色 |
| ------ | ------ | ------ | ------ |
| AUBO 机械臂 ↔ PC | 8888 | LF 分隔 ASCII | 臂=服务端, PC=客户端 |
| PC ↔ VisionMaster | 8000 | CRLF 分隔 ASCII | PC=客户端, VM=服务端 |
| EAI_BOX ↔ PC | 8765 | WebSocket (JSON+PCM) | PC 端推理：盒子=客户端, PC=FastAPI 服务端 |
| PC ↔ EAI_BOX | 8765 | HTTP/WS 语音服务 | 盒子端推理：盒子=服务端（推理在盒子 CPU）, PC=客户端 |
| EAI_BOX → PC 日志 | 8081 | WebSocket (JSONL) | 盒子推送，PC 落盘 |

代码分层（调整任务流程只改任务对象，加功能给服务对象加方法）：

```
cli.py                       Click 命令入口（embodied-agent：speech pc/eai-bridge、debug vm/robot 等子命令）；serve 收到首次退出信号后先关闭健康监控与网络资源，再等待 Uvicorn 活动请求退出
config.py                    统一配置层 AppConfig（.env 加载：IP/端口/阈值/运动参数集中管理）
config_committer.py          配置事务管家 ConfigCommitter：.env 更新的唯一入口（验证→diff→按分类表热应用→全成才原子落盘+换内存，issue #309）
runtime_config.py            统一现场配置包初始化、一次性旧数据迁移与完整性校验
atomic_io.py                 共享原子 JSON 持久化（临时文件写入、fsync、原子替换与可选写后校验）
health.py                    SystemHealthMonitor：统一管理 robot/vision/speech/eai_box/ai 健康快照、single-flight 探活、两次失败防抖与 health.transition 状态变化日志；SERVICE_ORDER/SERVICE_LABELS 是服务名单唯一来源，看门狗生命周期归组合根（issue #322）
motion/configuration.py      36 项运动动作目录、档案分配不可变快照、超档确认与原子持久化；由 MotionManager 与六类 flow 接入全部生产运动边界
agent/orchestrator.py        薄状态机：事件 → judge_intent → 任务对象 → 可取消 Task
agent/tasks/                 任务对象：SceneRecognitionTask / AssemblyTaskRunner（start() 编排服务调用）；AssemblyPositionPriorBuilder 建立可选同色候选位置先验（MappingStation 站位配置化）；BoardPoseFollower（板位姿跟随薄协调层：单口 resolve 消费 aggregate 裁决，误识别/不可重建/持久化失败中止该步）
agent/context.py             AgentContext（服务对象容器 + 协作式中止检查点）
agent/evidence.py            证据保存（data/evidence/，任务书硬性要求）
robot/client.py              RobotClient（async TCP，client 模式锁内惰性重连；ERROR 响应抛 RobotCommandError）
robot/service.py             RobotService：move_to/goto_waypoint/pick_at/place_at/reset；抓取位姿在垂直度 ΔR 右乘后按 tool_tip 回退杯尖 XY，使杯尖精确落在视觉目标上（issue #291）
robot/placement_composition.py PlacementCorrectionStack + 纯放置位姿合成：集中垂直度/人工校正/全局补偿/托盘补偿的施加顺序；新增 tool_tip 字段供抓取 compute_pick_target 做杯尖位置补偿（issue #291）
robot/pose.py                RobotPose / PickTarget 数据类；新增 nearest_square_alignment_rad（正方形 90° 对称就近对正，行进旋转恒 ≤45°，issue #268）
vision/vm_client.py          VmClient（async TCP 连接层，CRLF 单报文；锁内惰性重连）
vision/protocol.py           VM 协议策略层（VmProtocolV2：裸颜色/多点解析/ERROR·FAILED 弱匹配；VM_PROTOCOL 配置切换）
vision/service.py            VisionService：检测路由 + 同色消歧（`find_block`/`find_tray`/`find_block_detailed`/`find_tray_detailed` 新增 `hint_xy`/`exclude_near` 参数，调用方显式传入建图先验与排除点）/`confirm_placed`（OpenCV 分支消费 `measure_placement`）/`measure_placement`（落槽测量，块顶层 `PURPOSE_TRAY_BLOCK_TOP`，统一双帧复核 + 最近点 + `_CONFIRM_SLOT_TOLERANCE_M` 容差，返回结构化 `PlacementMeasurement`）；基坐标消歧；VM 后端维持旧口径；视觉不持有任务状态，台面模型归 `agent/workspace.py` 的 `AssemblyWorkspace` 统一拥有（issue #273 / ADR 0011 / issue #310 / issue #311）
vision/backend.py            DetectBackend Protocol（vm/opencv 切换接口）
vision/opencv/detector.py    OpenCV HSV 颜色检测管线（6 色复用，高斯模糊+形态学+轮廓+minAreaRect）
vision/opencv/detection_service.py DetectionService：色块检测统一入口 + SearchPolicy（PROFILE_THEN_DEFAULT / UNION / DEFAULT_ONLY）
vision/opencv/homography.py  HomographyModel（纯数学：单应性求解+像素→世界坐标映射）
vision/opencv/backend.py     OpenCVDetectBackend（CAPTURE+DetectionService+标定目录快照+位移补偿）
vision/colors.py             中英颜色映射（红 ↔ RED）
calibration/placement.py     放置专用六自由度刚体校正数学、样本模型与持久化仓库（启用样本平均、标定指纹绑定）
calibration/placement_session.py PlacementCorrectionService：自动抓放→贴近托盘→键盘六轴点动→确认样本的会话编排
calibration/board_pose.py    托盘整板位姿估计纯函数（观测六槽 constellation + 锚点 → 刚体变换 M；贪心剔离群 + 多数原则 + 框角交叉验证；不可重建诚实声明 None；issue #273 / ADR 0011）
calibration/compensation.py  放置自动补偿数学（issue #265/#268）：双层递推经验（全局+按托盘残差）；yaw 误差口径改为块-框相对角 frame_yaw_error_deg（复检块角 − 同托盘框角），旧「复检角−抓取角」改名 transport_rotation_deg 仅作诊断；新增 grip_angle_regression（落点偏差 vs 抓取角最小二乘回归，吸盘带载偏心测量通道）；复检偏差→修正推导（yaw 最右乘保吸盘轴向）、世界系偏差帧映射；rotate_deviation / CompensationEstimator.observed / rotated（纯函数：誊写式入账与板绑定旋转，issue #273 / ADR 0011 / #308）
calibration/compensation_experience.py  CompensationExperience：补偿经验状态管家（issue #308），已发布快照与事务提交的唯一拥有者；六个具名窗口（record_observation / set_activation / apply_board_follow / record_anchor / reset / reload）共享 prepare → persist → publish 流程与同一把提交锁，持久化失败时旧快照继续生效，杜绝学习写盘与页面启停交错的 lost-update
calibration/compensation_store.py PlacementCompensationStore + ExperienceState：统一承载补偿经验字段与三种指纹语义，store 以单一状态类型进出并持久化会话样本/恢复标记（runtime_config 标定目录）；schema v3→v4 增板位姿锚点（六槽 constellation）与板 yaw 偏移；v3 旧经验不清零、开局自举锚点（issue #273 / ADR 0011）
calibration/compensation_session.py PlacementCompensationService：六块双模式会话（学习=每块复检经 `CompensationExperience` 管家入账更新经验；验证=冻结经验出报告），随机错排映射，轮间人工摆回；补偿经验状态由管家持有，本服务只读消费 `current` 快照并经具名窗口提交变更（issue #308）；构造仅注入 `vision`，删除旧 `vm`/`backend` 参数与自建 `WorldState+VisionService` 死分支；本会话已放置落点 `_session_placed` 由会话持有，目标区现测通过 `find_tray_detailed(..., exclude_near=self._session_placed)` 复用 VisionService 20mm 就近排除，复检改为 `vision.measure_placement(...)` 统一双帧复核 + 最近点 + 槽位容差，失败文案区分为「双帧皆空」与「落点偏离期望槽位 X mm」，新增 `recheck_evidence_missing` 显式失败（issue #310 / issue #291）
calibration/tool_tip.py         工具尖点标定：多姿态压同一固定尖点，GETPOSE 最小二乘解法兰系杯尖向量 t̄（`solve_tool_tip` / `tip_offset_world` / `ToolTipResult` / `ToolTipSolveError`；≥3 压点、姿态多样性奇异值校验、残差 RMS≤3mm，issue #291）；`tip_offset_world` 同时用于抓取位姿合成
calibration/verticality.py    吸盘垂直度标定：带载倾斜的法兰系常量校正（ΔR = R_nom(rz_确认)⁻¹·R_jog，完整旋转不剥离扭转）+ VerticalityStore 持久化（`correction.json` + `tool_tip.json`，issue #291）；`fingerprint()` 内容并入工具尖点 t̄，失效链同 ΔR（issue #268 / #254 / #291）
calibration/verticality_session.py VerticalityCalibrationService：工具刚体标定会话（ΔR 阶段后新增可选尖点 t̄ 阶段：`start_tip_calibration` / `tip_jog` / `tip_press` / `tip_confirm`；零自动运动，x/y/z 平移步长 0.5/1/2/5/10mm + roll/pitch/yaw 旋转，45° 会话硬边界；`cancel` 覆盖新阶段，issue #268 / #254 / #291）
calibration/grid_shapes.py   GridShape 扫点网格形状对象体系（注册表按名解析；grid3x3/ring8/cross5/grid4x4，N 点扩展只动这里）
calibration/homography_catalog.py HomographyCatalog 标定层目录（作用域/持久化/迁移/热更新生命周期；默认层发布/降级/删除由单一 reconcile 维护）
calibration/homography_sweep.py HomographySweepService 标定扫点会话服务（会话 dataclass + 网格/合成/检测/求解编排；`__init__` 注入 `tool_tip_reader`，anchor 阶段有 t̄ 时把法兰 XY 补偿为杯尖（物块中心）XY，无 t̄ 维持旧口径；issue #127 / #291）
ai/client.py                 AIClient（AsyncOpenAI）
speech/client.py             SpeechClient（WS 事件分发，自动重连）
logging_utils.py             @logged 装饰器：方法级调用/结果/耗时/异常日志
transform/coordinate.py      坐标解算：VM 相机坐标 → 吸盘机器人基坐标
net/tcp_line_client.py       TcpLineClient 行分隔 TCP 基类（锁内惰性重连+探活+连接/事务失败冷却+终止型 close；deadline 覆盖排队/建连/写/读全链路；显式连接状态机含冷却过期后半开探测 HALF_OPEN；冷却期内快速失败，防离线雪崩；RobotClient/VmClient 共用）
gui/                         Web GUI：FastAPI + Socket.IO 后端 + frontend/ 前端（routes.py 保持 create_router 公开入口，api/ 按领域注册 REST adapter；日志/标定/放置校正/点位页面）
debug/                       模块级调试 REST API（/api/debug/*，机械臂 jog 等，独立于业务路由）
```

- 语音推理位置双模式（ADR 0008）：PC 端推理（现状，EAI_BOX 只做音频采集/播放，所有 AI 推理在 PC 完成）与盒子端推理（新增，唤醒/VAD/ASR/TTS 全部在 AI 盒子 CPU 上运行，PC 仅作为客户端）。
- 部署到盒子的代码分两个自包含包：`deploy/linux/bridge_dist/`（音频桥，PC 端推理用）与 `deploy/linux/speech_dist/`（盒子端推理用，模型部署到盒子 ~/MyProj/speech_models）；改 `speech/` 相关源码必须同步对应部署包，见 `speech/AGENTS.md`。

## 重要约束

- **⚠️【强制】`src/` 与 `tools/` 依赖方向已翻转**：
  1. `src/` 禁止静态 import `tools/` 的任何模块——产品代码不得依赖辅助包。唯一例外：CLI 经 `importlib` 动态加载 `tools/*/main.py` 插件（冒烟服务启动机制），以及 tests/ 经 `sys.path.insert` import 工具包。
  2. `tools/` 可以 import `src/`：调试/测量/诊断工具可复用 `src/embodied_agent` 的既有公共能力（检测管线、单应、位姿等）。
  3. "不得侵入 `src/`"含义保留但重定义：`tools/` 不得在 `src/` 中创建或修改文件；不得要求 `src/` 为工具新增或修改接口——工具确需 `src/` 尚不具备的通用能力时，该能力须作为 `src/` 自身的改进独立评审落地，禁止只服务单一工具的私有钩子。
- **面向对象范式（强制）**：业务封装为服务对象/任务对象的单元组件。服务对象暴露高阶方法
  （如 `robot.pick_at(pose)`、`vision.find_block(color, pose)`），调用方不关心内部实现；
  任务对象内部编排各服务对象的方法。新增功能 = 给服务对象加方法 / 加任务对象，
  不得在路由/CLI 里堆过程式逻辑。服务对象方法不得引入大的性能问题（禁止隐式阻塞、
  禁止无谓的重复连接/重复加载）。
- **同一功能禁止重复实现（强制）**：一个功能在仓库里只允许有一处实现，调用方一律复用，
  不得复制粘贴出第二份。已发现过的四类违规，禁止再犯：
  1. **工具函数复制**：如原子写 `_atomic_write` 曾在 `calibration/` 下有 4 份逐字相同的副本。
     跨模块共用的通用能力提到共享模块，不要每个 store 抄一份。
  2. **测试 fake 复刻生产数学**：测试替身只许伪造 I/O（连接、拍照、运动下发），
     **不得重写业务算法或位姿合成逻辑**。fake 里抄一份生产公式，等于让测试给自己的副本背书——
     生产代码改了而 fake 没跟，测试照样全绿（issue #272 的补偿收敛回归就踩在这上面）。
     生产逻辑难以在测试中复用时，说明该逻辑该被抽成不依赖 I/O 的独立模块，而不是抄一遍。
  3. **同一结果重复计算**：一次流程里对同一份数据反复解算（如会话收尾对同一批样本
     两次最小二乘拟合），既浪费也可能给出两个不一致的结论。算一次，多处消费同一结果。
  4. **同一状态多处拆装**：同一份结构化状态不要在 N 个地方用字符串键手工读写。
     给它一个类型（dataclass/值对象），让字段增减只动一处——宽 dict 加带默认值的多 kwarg
     落盘接口，会把"漏传一个字段"从报错退化成静默行为变更。
  发现重复时的正确动作是**合并到一处**，不是"再抄一份并努力保持同步"。
- **任务二工作区 aggregate（issue #311）**：台面模型统一由 `src/embodied_agent/agent/workspace.py` 的 `AssemblyWorkspace` 拥有；`VisionService` 只观测、不持有任务状态；`AssemblyStepExecutor` 经 `BoardPoseFollower.resolve` 单口消费「继续/中止 + 目标托盘」裁决，不再驱动两阶段 interface。
- **修改不得破坏已有业务逻辑**：改动以"新增方法/新增类"为首选；必须改已有方法时，
  对外签名与语义保持不变（任务对象/页面无感知），并保证既有测试全部通过。
- **禁止在事件循环中调用阻塞 I/O**：所有 socket/HTTP/子进程调用必须 `await`；新增耗时操作一律 async。同步 CPU 密集（如 TTS 合成）放 `run_in_executor`。
- **日志分级**：业务方法日志用 `@logged("模块")`（info，Web 可见）；wire 级收发用 `@logged("模块", level="debug")`（只进 .log 文件，Web 默认隐藏）；异常自动记 `{方法}_error`（error，必上浮）。服务对象构造时接 `logger` 参数（None 则静默）。运动流程（motion/flows）的执行日志例外：按 issue #224 最小运动日志规格，每次业务运动前输出结构化 JSON（流程、业务操作、动作 ID、实际档案、配置 revision、超限状态；复合抓放一条日志携带三段映射），复用 `AgentLogger.log` 而非 `@logged` 装饰器，故不套用上述自动调用/耗时记录。
- **排除 `hardware_refs/aubo_dev/`**：该目录是旧版 HTTP 协议实现，已 gitignore，不要参考或修改。
- **所有的网络服务都要对标交换机**：PC 与 AUBO 机械臂、VisionMaster、EAI_BOX 等硬件通信时，优先使用有线以太网/交换机所在网卡的 IP。自动获取本机 IP 时，必须优先选择有线接口（如 `以太网`、`Ethernet`、`eth*`），其次才是无线（`WLAN`、`Wi-Fi`、`wlan*`），并过滤掉虚拟/VPN/回环地址。最终用户仍可手动覆盖。
- **无现场网络**：比赛现场不提供网络，大模型可用本地或云端 API 但需自备网络。
- 源码在 `src/embodied_agent/`，hatchling 构建，入口 `embodied_agent:cli`（Click）。
- 测试中需要真实模型文件的集成测试会自动跳过，无需 GPU 即可跑单元测试。

## 安全规则（严格执行）

- **禁止过多兜底机制**：不要写层层 fallback/try-except 嵌套。错误该抛就抛，该停就停。过度兜底会掩盖真实问题。
- **禁止删除系统文件**：不得删除机器人系统文件、VM 配置文件、模型文件、.env 等。删除操作一律先确认。
- **禁止高危操作**：不得执行 `rm -rf`、`git push --force`、格式化磁盘、覆盖未提交代码等不可逆操作。
- **已有业务逻辑非必要不重构**：已测试通过的模块（speech、hardware_refs/aubo_pe Lua）不要动，除非明确要求。
- **git 提交分工**：大量变更的提交委派给 `.claude/agents/git-committer.md` 子代理（haiku，按逻辑分组拆分 commit）；少量变更由用户自己提交，agent 不要顺手 commit。
- **文档修改分工**：文档修改委派给 `.claude/agents/doc-editor.md` 子代理（haiku）——主对话给出修改点，子代理核验事实后落地；禁止虚构、禁止改代码。
- **前后端通信必须严格对应**：API 路径、字段名、事件名必须前后端一致，改了后端必须同步前端。
- **代码与文档同步（强制）**：改动涉及以下情况时，必须同 commit 更新对应文档——新增/删除/重命名顶层目录或 `src` 模块（更新根 `AGENTS.md` 根目录速查表/代码分层）；改变某模块的文件结构、接口、端口、配置项（更新该模块的 `AGENTS.md`）；前后端 API/事件名变化（更新 `gui/AGENTS.md` 对应表）。文档找不到对应条目时先补再改。

## 开发日志

每次开发会话（只有修改了代码才需要写，如果没有代码更改则不用做这个操作）必须在 `docs/devlog/<YYYY-MM>/` 下创建或追加日志文件（按月份归入对应子目录，如 `2026-08/`），命名格式：`YYYY-MM-DD-<主题>.md`。

日志内容至少包含：

- 本次修改了哪些文件
- 新增/变更的功能点
- 测试结果（通过/失败/跳过）
- 遗留问题或下一步计划

> 开发日志是项目交付物的一部分，不得省略。

## 目录结构约定

### 根目录速查

| 目录 | 作用 | 备注 |
| ------ | ------ | ------ |
| `src/` | 源码在 `src/embodied_agent/`，见"架构概览" | — |
| `tests/` | 测试，按功能模块分子目录 | 见下文 tests/ 小节 |
| `tools/` | 独立辅助工具包（VM/AUBO 冒烟服务等） | 见下文 tools/ 小节；`src/` 禁静态 import `tools/`，`tools/` 可复用 `src/` 公共能力 |
| `assets/` | 预合成语音素材（`speech/*.wav`：唤醒应答"我在"、任务开始/完成播报等） | — |
| `backup_plans/` | 未启用的备选实现（"盒子本地推理"旧方案，详见其 README） | 不参与主线构建/引用/CI，仅主线无法运行时考虑 |
| `runtime_config/` | 统一现场配置包：清单、点位、运动动作分配、颜色档案、Homography 层、放置校正样本与证据 | 运行时生成；启动时完整校验，仅在目录完全不存在时一次性生成/迁移（旧 `calibration_data/` 曾为首次迁移源，已收口清理） |
| `data/` | 运行时业务数据：证据（evidence）、图池（image_pool）、拍照图片（images/real）、日志（logs） | 已 gitignore，运行时生成；旧 `data/waypoints.json` 仅作首次迁移源，迁移后保留 |
| `deploy/` | 部署到 EAI_BOX 的 Linux 包：`linux/bridge_dist/`（自包含音频桥接，PC 端推理）+ `linux/speech_dist/`（盒子端推理语音服务，模型部署到盒子 ~/MyProj/speech_models）+ `remote_deploy.py`（一键 SSH 部署，`--package` 选目标） | 改 `speech/` 相关源码必须同步对应部署包 |
| `docs/` | 文档：`design/` 设计文档、`devlog/` 开发日志（按月份子目录归档）、`agents/` agent 指南、`adr/` 架构决策记录、协议/环境/调试指南 | — |
| `hardware_refs/` | 参考资料：`aubo_pe/`（AUBO 主程序 + 中文注释版）；`aubo_dev/` 已 gitignore 且禁止参考/修改 | aubo_dev 禁令见"重要约束" |
| `speech_models/` | 语音模型文件：`asr/`（sherpa-onnx）、`tts/`（piper 中/英文）、`speech_resources/`（silero VAD + Azure 唤醒表） | 已 gitignore |
| `kws/` | sherpa-onnx KWS 唤醒模型、评估与实时录音演示脚本（产品唤醒引擎 kws 的模型目录）；模型文件与评估样本 `train_data/` 均 gitignore，脚本入库 | 模型来源：k2-fsa/sherpa-onnx kws-models（WenetSpeech 中文），见 speech/AGENTS.md |
| `赛事文件/` | 比赛任务书、AUBO 用户手册/脚本接口、VisionMaster 帮助文档 | 已 gitignore |

### tests/

按功能模块分子目录，每个子目录对应一个业务域：

```
tests/
├── agent/      # Agent 编排 + 核心模块（含机械臂/VM 客户端、冒烟服务）
├── ai/         # 大模型连通
├── deploy/     # EAI_BOX 环境 + 部署包
├── gui/        # 前端/日志查看器
├── infra/      # 日志装饰器等基础设施
├── vision/     # 视觉链路（OpenCV 检测、标定、VM 适配）
├── net/        # TCP 行协议客户端
├── speech/     # 语音全链路
├── debug/      # 调试路由（机械臂调试接口）
└── e2e/        # 端到端冒烟
```

- 新增测试文件放入对应功能目录，不要放在 tests/ 根目录。
- 目录名不得与 Python 标准库重名（如 logging → infra）。
- 各目录详细覆盖范围与运行方式见 [tests/AGENTS.md](tests/AGENTS.md)。

### tools/

每个工具独立成包（包名即工具名），详见 [tools/README.md](tools/README.md)。

新增工具 `replay_parser/`：实测数据快照解析器，输入解压后的 `data/` 快照目录，解析 `logs/` 主日志并关联照片、`CAPTURE` 事件、点位、`calibration/` 标定文件，输出结构化时间线（issue #171）；CLI 入口为 `uv run python tools/replay_parser/main.py <data目录> [-o 输出]`。

新增工具 `vision_error/`：视觉误差测量工具（issue #255/#257），自一致性测量 + 离线重算 A/B；落盘 `data/vision_error/`，CLI 入口为 `uv run python tools/vision_error/main.py measure|recompute`。

冒烟服务架构（离线联调用，替代真实硬件）：

| 工具 | 启动方式 | 端口 | 技术栈 |
|------|----------|------|--------|
| `vm_smoke_server/` | `debug vm` | TCP :8000 + HTTP :9090 | socketserver + 手写 HTTP |
| `aubo_smoke_server/` | `debug robot` | TCP :8888 + HTTP :9091 | asyncio + aiohttp |

`aubo_smoke_server` 内部结构：

- `state.py`：ArmState（位姿 + IO + 四元数运算 + IK 越界检查）
- `server.py`：asyncio TCP 服务端，完整实现 `robot_tcp_server.aubo` 的 13 条命令（运动命令含可选速度挡位字段）
- `web.py`：aiohttp REST API（位姿/IO/预设/错误注入/延迟/命令终端/连接数）
- `static/index.html`：单文件 Web 控制台（深色主题，500ms 轮询）
- `data/presets.json`：预设位姿（git 跟踪，Web 可编辑）

冒烟服务与 `src/` 的关系：CLI（`src/embodied_agent/cli.py`）通过 `importlib` 动态加载 `tools/*/main.py` 并传 argv；该动态加载是新规则下 `src/` 对 `tools/` 的唯一例外（动态插件加载，非静态 import，产品代码不得静态依赖辅助包）。冒烟服务不 import `src/` 的任何模块。测试通过 `sys.path.insert` 直接 import 冒烟服务包。

## 补充说明

- 可在子目录放置 `AGENTS.md` 提供模块级指导（自动加载）。
- 可创建 `AGENTS.local.md` 存放个人本地配置（不提交版本控制）。
- 在 `./赛事文件` 你可以看到比赛相关的要求，以及aubo机器人相关的接口内容以及视觉嗯VisionMaster相关的内容，但是我们现在主攻的是OpenCV
- `./hardware_refs` 是无关紧要的东西

## Agent skills

### Issue tracker

Issues 追踪在 GitHub Issues（lscatfish/Embodied-Intelligence），使用 `gh` CLI 操作。详见 `docs/agents/issue-tracker.md`。

### Triage labels

使用默认五标签（needs-triage / needs-info / ready-for-agent / ready-for-human / wontfix）。详见 `docs/agents/triage-labels.md`。

### Domain docs

单上下文布局：领域文档在 `docs/design/`，源码在 `src/embodied_agent/`。详见 `docs/agents/domain.md`。
