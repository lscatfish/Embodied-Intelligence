# Changelog

本文件记录 `main` 分支上每个正式版本的显著变更。版本号与 Git 标签一一对应，版本真相源为 Git 标签。

## [Unreleased]

### Added
*（待下次发布整理）*

### Changed
*（待下次发布整理）*

### Fixed
*（待下次发布整理）*

## [1.2.0] - 2026-10-01

> 正式版本，随 final→main 集成 PR 发布。上一版 v1.1.0-rc.1 为实验性预发布；本版覆盖自 v1.1.0-rc.2（2026-09-25 上机实测通过版回退锚点）以来 final 侧的变更，主要承载任务卡识别切 DeepSeek 云端、任务二鲁棒性修复（#1943/#1944/#1947/#1948/#1949）、标定锚定对心（#1942）、task2_verify 黑盒验证套件（#1963）与开源准备（测试清理 + 契约颜色档案 #1956 + 第三方申明复审）。按 final 现状发布，#1957 曾合入 main 后被临时回退的变更随本版一并重新进入 main。

### Added
- 任务卡识别切 DeepSeek 云端 quadrant 四图直读模式（issue #1945）：180° 倒置检测与转正、`ai_card_mode` 四图直读开关、probe 探活带 Authorization 头（无头 /models 401 假离线修复）、云端发图压到 1080P（四图 base64 实测 7.4MB→~1.8MB/请求）。
- AI 客户端双端点延迟对冲 `HedgedAIClient` 进业务流程；AI 单次请求超时 120s→25s 并优化超时处理。
- 注入式命令 `POST /api/task/direct`（issue #1963 配套）：清单直给开跑 task2，零 AI/语音，赛前调试与黑盒验证共用（runner preset_steps 跳过任务卡拍照解析）。
- 标定锚定对心（issue #1942）：`locate` 有模型分支按块心重贴并更新会话锚，生产路径实测粗贴 2.93mm→0.88mm；自检舞步提速（平移 FAST/旋转 MEDIUM 新原语 + 扫点蛇形序）。
- 机械臂端点执行误差注入（σ 默认关，验证 rig 对齐实机 0.03mm 口径）。
- `runtime_config` 仿真/实机一键切换（`switch_runtime.py sim|real`）：仿真台面 z=0 与实机桌面 +66.486mm 垂直基准差经点位/模型整体平移闭合。
- 赛场急救四件套（40 分钟调试窗零思考诊断脚本）。

### Changed
- 开局建图恒建全六槽（issue #1944）：`build` 去 tasks 按卡过滤，小卡（总决赛 1+1 叠放）遇裁判挪盘后不再单锚不可重建（R5 最严扰动 0/2→2/2）。
- 实体块冒充同色槽两路修复（issue #1948/#1949）：建图歧义槽名义网格刚体推断 + 全板观测 placed 当帧位置回填排除（#1943 排除集跨局失效收口）。
- 大扭转复测误报双修复（issue #1947）：副位零检出回落主位重测 + 叠放依赖改物理裁决；已放块标记顶替锚点时保留槽框角（学习后经验扛大扭转）。
- 恢复搜索全板观测接入已放块位置排除（issue #1943）：`observe_board` 槽候选复用 `select_candidates` 先排除后择近，S3 局部可见 4/6→6/6。
- 颜色档案路径跟随 runtime 根（issue #1965）：`OpenCVDetectBackend` 显式传 `ColorProfileStore(base_dir=runtime_paths.colors)`，不再落 `COLOR_CALIB_DIR` 硬编码。
- 视觉检测口径对齐：内置默认色表按 2026-09-27 当日实机档案重标；兜底色表紫/粉窗分离收边（紫上限 166→149、粉定格 (151,169)，九色 H 轴零串色重叠）；颜色检测对齐标定页语义（实例优先/默认兜底 + 粉窗 H 下限回修 150）；默认青窗下限 90→87（渲染青 H=89 一格漏检）；复检远候选弃用补完 + 足迹门 1mm→8mm；入槽中心门 10→20mm（赛前夜裁决，绝不误杀好步）。
- 任务二播报中性化（失败步/对齐失败/结算句不再暴露失败措辞，决赛裁决）；任务一场景提示词删掉顺序要求（四旋转版本下上下左右无定义）。
- 仿真对齐实机终局：点位坐标级对齐 + 托盘结构实测化 + 相机挂装重解 + 腕灯过曝根治；实测几何固化（块高 16mm/板厚 2.6mm/骑板容差 1e-3 + 畸变旧键退役 + 携带偏心重标 4.0°）；渲染九色对齐 2026-09-27 实机档案中位（光照补偿 S0.75/V1.05）。
- 卡图上传/渲染消费统一降采样长边 1600（大图解码 RGB8 达 19~38MB 撑爆 WebGL 纹理卡死出图页根因，原始字节仍为存档真值）。
- 测试输出留档改为本地临时档不入库（`docs/devlog/<当月>/test-runs/` 已 gitignore）。

### Fixed
- camera 杯偏心含键读兼容到期删除（issue #1976）：`cup_eccentricity_xy` 含键 golden 用例与 `store.py _KEY_ABSENT` 哨兵/双 sha 分支同批移除（含键读兼容到期）。
- 第三方许可例行复审（issue #1981）：五类零漂移 + SPDX 三处缺口修复（标识符拼写错/空 `__init__`/`.githooks` 脚本）。
- 契约颜色档案（issue #1956）：raster 引擎渲染紫块撞紫粉死区（H>149）漏检——契约六色门/畸变节走 `contract_colors/` 档案路径（用户裁决方案），渲染色值零改动。
- 推压学习吸收底噪场景（issue #1939 ①B）：真实补偿链实测收敛 0.671mm ≈ 底噪。
- `.env` 退出版本控制（含 API key 不得入库）+ 删除 `.env.save` + gitignore 挡 `.env.bak*`（本机实机 env 备份含 API key）。

### Removed
- KWS `train_data` 与配套评估脚本退役（issue #1959）：零训练，阈值结论已锁进测试回归。
- `align_sim_today` 一次性对齐脚本退役（issue #1961）：9-28 使命完成，成果存档 `sim_layouts`。
- task2_verify rig 影子装配退役（issue #1979）：仅删进程内链 10 文件，per-scene fixtures 全保留（用户裁决 2026-10-01：agent 服务原生覆盖放置/标定链）。
- 局中板跟随整族退役（#1949 修复后不再需要）+ 复检默认范围再认；无消费老照片资产删除（测试与数据同生共死）。
- 测试清理（#1957 开源准备批）：HomographyModel 孤儿模块退役、板跟随退役死链清理（4 个零构造方类型/死枚举/abort_reason 字段/前端死词条）、pack4 数据集退役僵尸与空壳（测试与数据同生共死）。

### Docs
- 合并 main 必须用户在场立规（2026-09-30 用户裁决）：任何 PR 合入 main 前必须用户过目，无人值守会话禁止代理自主合并。
- 开源准备（#1957）：泄漏扫描处置（零真实凭据/零个人信息/零公网 IP，deploy `.env` 现场值占位化）+ 第三方申明开源前复审。
- 测试修剪评估报告 A/B 区 + 测试修剪日志（耗时基线：全量 232s/快速通道 76s）+ 到期删项落 issue 跟踪（#1976/#1977）。
- rig 退役链接清理（tests/AGENTS 两处 + simulator AGENTS 一处 + 设计文档一处，活文档零陈旧引用）。

### Tests
- 测试修剪（issue #1972）：删 trivial/跨层重复锁 + 旋钮端点样板收敛共享参数表 `test_panel_knob_contract.py` + `ai_mock` 锁私有直测改写公开接口断言 + `service_status` 聚合层瘦身。
- task2_verify 黑盒验证套件（issue #1963）：生产双进程 + 注入式命令 + 场景化 fixtures 19 套 → 17/17 全绿（方块样本富集 #1970 + 站位表口径 + 子站位重采）。
- 黑盒自举链：标定自举（生产 GUI 标定链当场发布模型与平面，替代固化模型位姿解算漂移）+ 场景摆场 dump 器 + 注册表驱动 + 逐场景判卷 + 档案毒化。
- 契约颜色档案（issue #1956）：三渲染引擎生产采样入库 `contract_colors/`，契约六色门/畸变节走档案路径（与实机生产方式同构）。
- 测试质量扫描顺手修复（#1957 批）：pack4 数据集退役僵尸、板跟随死链、HomographyModel 孤儿模块、跨目录重复锁、层内重复用例净删约 1900 行 / 109 条。

## [1.1.0-rc.1] - 2026-09-08

> 实验性预发布版本。开发基自 v1.0.2 后由 building 切换至 final（building 紧急冻结，issue #1798），本版为 final 侧首次集成发布；主要承载 2026 总决赛等高九块适配（issue #1806/#1810 决策地图与总施工）。

### Added
- 总决赛等高九块与动态任务适配（工包 A-G，PR #1826）：等高 30mm 九色方块仿真建模、动态 N 次入槽 + M 次两层叠放、局部失败继续与准确完成报告、持块异常原位归还与恢复、现有多档扫点自动估计有效焦距。
  - 有效焦距自动估计（issue #1811，工包 A）：结构列 Gram 分解估计内参、3 组分层留出质量闸、`estimated` 才发布（f/k 成对重参数化）、诊断随模型存档、GUI 三态展示。
  - 九色分域颜色档案（issue #1812，工包 B）：九色词表（BLOCK/TRAY/BLOCK_ONLY）、`block_specs` 顶面规格单源、托盘消费点锁定六色、三色 HSV 仿真初值、catalog API 与前端唯一色表。
  - 等高任务几何（issue #1813，工包 C）：`TaskGeometry` 四表面接触高度（T+H/S/S+H/S+2H）、表面检测双指纹闸、层判别、S+2H 复检门、原位四态检查、双帧携带判别、板锚点 S+H。
  - 任务结果契约（issue #1809，工包 D）：AI 四字段（target_kind/target_color）分域解析、`summarize_steps` 三态唯一统计、仅全成功返 True、unresolved 占位。
  - 两层叠放（issue #1814，工包 E）：`compose_oriented_place_pose` 定向放置（wrap90 一次施加/偏心一次回退）、`Workspace` PlacementRecord 单表、AssemblyStepState/phase、承载现拍 + 持块再测。
  - 持块原位归还（issue #1815，工包 F）：`reset_checked` 严格复位回执、`AssemblyRecovery` 八步确定流程、`AgentState.ERROR` 首次接线 + MotionHub 闩（force 不可绕）、语音复位入口。
- 仿真渲染真实性增强与总决赛仿真场景化移植（issue #1426 排期 12 票，PR #1803）：光照氛围对齐真机实拍（顶灯 IBL/主光/阴影软化）、色块打印质感斑驳、表面瑕疵程序纹理、托板泡沫板材质、通光量（曝光增益）面板可调、仿真相机焦距面板可调（FOV/fx 旋钮）、出图颗粒/噪声水平对齐真机实测（issue #1419）、逐块高度可调、九色方块建模（可选启用）、任务卡 A5 尺寸（148×210mm）、布局 schema v2（纯化摆位 + 与 profile 正交组合 + v1 自动迁移）、托盘框线线宽面板可调 + 4096 画布。
- profile 设备档案系统（issue #1409）：存储层与 schema（`data/sim_profiles/` + 校验 + 激活指针）、面板 profile 选择器（新建/切换/保存）、既有旋钮收纳迁移（畸变 + 框线线宽 → profile）。
- 单叠放 1+1 e2e 用例（PR #1845）：叠放步 S+2H 复检前回目标区观察位。

### Changed
- 开发基 building → final 迁移（issue #1798，PR #1799）：building 自 2026-09-06 紧急冻结，Agent 叙述与 CI 触发迁移至 final；同步移植技能变更（PR #1800，top-level-design 新增 / delegated-implement 收口补遗 / serial-issues 删除）与 Windows 符号链接基建（PR #1802，CLAUDE/.claude/skills 符号链接 + 检出自动重建）。
- 标定形状收敛（issue #1820，PR #1827）：只保留每档 ≥8 点选项，与焦距估计留出下限一致。
- 前端构建产物 dist 退出版本库（PR #1828，摘取 building 06164ff2，反转 #631）。
- 对象摘要启发式改 `__log_summary__` 显式协议 + 恢复 `inspect_source_origin` 结构化日志（issue #1822，PR #1830）。
- `origin_inspection` 基准帧环带块体剪影口径统一 + 四态子函数拆分（issue #1823，PR #1832）。
- HomographyView 色值表统一消费颜色目录 store（issue #1824，PR #1833）。

### Fixed
- 报告 `dependency_seq` 完成/失败步补齐（issue #1844，PR #1847）：成功/失败步同样携带 dependency_seq 承载序号。
- 共享色表还原为 final 六色（PR #1804）：修复 #1803 移植引入的九色污染。

### Removed
- 手动六自由度放置校正机制整套退役（issue #594，PR #1801/#1805）：校准模块退役、`PlaceHeightOffsetStore` 残留写接口删除（store 成真正只读）。
- 焦距估计 1108.5 兜底常量删除（工包 A，issue #1811）。

### Docs
- final 总决赛适配规划与施工交接（issue #1806/#1817，#1817）。
- 总决赛任务书移入与文档收口、场景覆盖对照表（issue #1816，工包 G）。
- 施工交接细化要求文档（PR #1404）。

### Tests
- 测试质量全量扫描十票顺手修复（issues #1834~#1843，PR #1846）：恒真/零敏感断言、复刻生产数学、裸 sleep、源码文本级断言、退役残留、gui payloads 工厂缺口等收敛。
- 测试卫生：跨文件私有装配 import 收敛 testkit（issue #1821，PR #1829）。
- 总决赛 4+0 e2e 与场景覆盖对照表落地（issue #1816，工包 G）。

## [1.0.2] - 2026-09-03

### Added
- MVS SDK 直连采图后端（PR #1326）：新增 `vision/mvs.py` MVS 后端模块与 `vision/capture.py` 统一采图接口，支持海康威视 MVS SDK 原生直连，与 VM 客户端方案并存双备。

### Changed
- 视觉采图后端配置化（PR #1326）：`runtime_config.toml` 新增 `vision.backend` 配置项，CLI 与 GUI 统一通过配置选择 VM/MVS 后端；`config.py` 新增 `BackendChoice` 配置模型。
- 视觉服务接口适配（PR #1326）：`VisionService` 统一 `FrameSource` 抽象，`opencv/backend.py` 等存量后端对接 `FrameSource` 契约。

### Fixed
- MVS 双轴评审问题修复（PR #1326）：`d7bd5484` 补全测试用例覆盖，修复相机模型与采图链集成点。

### Docs
- VM 与 MVS 双方案设计文档（PR #1326，`6c38fc6d`）：`docs/design/03-vision.md` 记录 VM/MVS 双方案架构选择、配置切换与演进路线。

### Tests
- MVS 采图新增测试（PR #1326）：`tests/embodied_agent/vision/test_mvs_capture.py` 完整覆盖 MVS 后端协议与采图流程；`test_backend_protocol.py` 统一后端契约测试；`test_frame_source.py` 帧源抽象测试。

## [1.0.1] - 2026-09-02

### Added
- 新增 `sync-third-party-licenses` 工程技能（PR #1319）：第三方许可全量审计 + SPDX 声明维护唯一口径，承接常开指导 #727 关闭后的落地追踪。

### Changed
- README 补全为完整 onboarding（issue #1320，PR #1321）：项目概览、核心能力、项目结构快照、快速开始、文档导航。
- THIRD_PARTY_LICENSES 全量第三方依赖审计（PR #1318）：补 playwright/onnxruntime 条目、前端措辞修正、审计结论落档。
- native sidecar wheel 附 Apache-2.0 LICENSE/NOTICE 与第三方许可声明（NIS MIT + OptiX/CUDA 合规记录，issue #1317）：THIRD_PARTY_LICENSES 补 OptiX/CUDA 条目，native/AGENTS.md 同步打包许可配置。
- 源码文件头 SPDX 声明按分支分期补齐（常开指导 #727）：simulator render 子包与 web 静态脚本、tests、tools optix_probe benchmark、native simulator_optix 源码与测试。

## [1.0.0] - 2026-09-02

### Added
- 仿真渲染 OptiX 原生后端（issue #909 长线，ADR 0025）：pybind11 接入与 OptiX SDK 编译要点（PR #911/#912）；C++ OptiX sm_120 生产 native wheel 与原生验证闸（issue #924，PR #937）；共享渲染契约 RenderState/RenderSnapshot 与 WebGL 迁移（issue #923，PR #928）；OptixRenderer 接入与启动期分级后端选择（issue #925，PR #946）；WebGL/OptiX 双闸对拍、共享渲染契约与默认档裁决（issue #926，PR #950）。
- OptiX 渲染能力批次（issue #947 系列）：任务卡像素契约、不可变快照与 WebGL 去 /api/cards 旁路（issue #960，PR #968）；OptiX UV/CUDA 任务卡纹理与增量热更新（issue #955，PR #969）；glTF metallic-roughness PBR 材质 + MIS 光传输 + 材质 SBT 热更新（issue #959，PR #979，ADR 0026）；全分辨率默认、运行时档位热切与缺省 auto（issue #961，PR #973/#974）；OptiX steel/paper 程序纹理族对齐（issue #956，PR #985）。
- 版本化程序纹理生成器与跨后端契约（issue #981–#984）：程序纹理接入材质档案、快照与 WebGL，OptiX roughness/normal 接入，跨后端集成验收与人工对拍闸。
- 杯尖偏心双触拆分为独立工具标定模块 `calibration/tool`（issue #735，PR #1158）：相机标定页摘除杯尖双触 UI、新增工具标定页，偏心数学迁入 tool.math。
- building/sim 长期分支合并式同步 skill（issue #1009，PR #1010/#1012/#1013）；前端构建产物固定文件名 + 静态托管 no-cache 缓存头（PR #1005）；worktree 建树钩子自动初始化 uv 环境（PR #994）。

### Changed
- 域子包归位批次（SI-1~6）：vision VM 协议策略层归位 `vision/vm/`（issue #931，PR #964）；robot `placement_*` 收编 `robot/placement/` 域子包（issue #932，PR #941）；agent `assembly_*` 收编 `agent/tasks/assembly/` 域子包（issue #933，PR #944）；gui/ops `.env` 编辑三胞胎收敛 EnvFileStore 单一实现（issue #934，PR #940）；gui/api `placement_*` 收编 `gui/api/placement/` 域子包（issue #935，PR #942）；speech 12 文件按运行时上下文收编 `client/` 与 `pc/` 子包（issue #936，PR #943）。
- 部署器收编：CLI remote_deploy 向 GUI 部署器对齐（PC 代理/互斥/linger 验证/传输归一，issue #1294，PR #1304）+ sudo 密码经 stdin 通道写入；两部署器公共骨架收敛 `_SshDeployerBase` 单一实现（issue #1074，PR #1272）。
- waypoints/zones goto 收敛到 `ManualMotion.goto_named`，删除 `robot_move_to` 双实现并接入 motion_hub 互斥闸（issue #1293/#1062，PR #1301/#1274）。
- uv 默认源换回官方 PyPI，清华源降级为显式备用（issue #972，PR #1298）；pytest 并发上限 16→8 + render_gpu 机器级跨会话锁（PR #1182）、OpenBLAS 线程池预留钳制（PR #1184）、uv cache-keys 修正 optix wheel 陈旧安装（issue #1193，PR #1196）。
- 退役 codebase-memory-mcp 代码图谱索引机制（issue #1305，PR #1311）；sync-building-sim 技能移入 `.agents/retired-skills/`；删除 orchestration-state.md 批量处理记录（PR #1302）。
- 全仓 AGENTS.md 同步梳理（issue #997，PR #1001/#1313–#1315）：去叙事/去冗余/与代码对齐，测试树词典补齐与叙述精简。

### Fixed
- 原子写与落盘批次：waypoints.json 原子写断电位不留半截文件（issue #1030，PR #1262）、motion `_write_document` 收敛 atomic_io（issue #1032，PR #1264）、补偿会话 report.txt 原子写 + 卸载线程池（issue #1038，PR #1265）、迁移 journal 化 ΔT_mean 折算可补完（issue #1047，PR #1250）、迁移触发补代际边界阻止调试样本再折算（issue #1046，PR #1267）。
- 阻塞 I/O 与事件循环批次：CAPTURE 存图路径下放线程池（issue #1099，PR #1255）、gui /logs/read_before 整文件扫描卸载线程池（PR #1252）、sim web 布局/工具头配置端点 to_thread 下放（issue #1105，PR #1221）、speech 事件循环内 WAV 读写与子进程启动改异步（issue #1056，PR #1248）、cli 浏览器就绪探测改原生异步（#1022，PR #1241）、关停收尾清单收敛单一来源修 zip(strict) ValueError（#1020，PR #1257）。
- 会话锁与取消竞态批次：placement cancel 分流判定移入锁内（#1045，PR #1258）、plane/sweep 步骤驱动守卫移入锁内（#1053，PR #1256）、补偿会话收尾链 I/O 失败不再卡死 RUNNING（#1033，PR #1254）、homography/plane start 非会话异常释放 hub 激活（#1063，PR #1276）、homography scan index 重扫不再改写会话游标（#1041，PR #1270）、低点数网格形状 cross5/grid2x2 start 即拒绝（#1042，PR #1260）、net open() 区分他方/自取消（#1037，PR #1253）、probe 冻结分支收窄到持锁语境（#1036，PR #1279）。
- 语音修复批次：RealtimeSession 跨 chunk 残差凑窗不再补零进 VAD/ASR（#1054，PR #1288）、capture_iter 改自限时 Queue.get 消除线程泄漏（#1055，PR #1286）、speech_end 后重置 gap 基准（#1059，PR #1283）、Qwen3-ASR 失败不再静默吞掉并落地 asr.failed（#1058，PR #1281）、cancel_speak 捕获超时不被冻结拖垮（PR #1176）、stop() 检查 taskkill 退出码（#1070，PR #1233）、/v1/tts 成功契约与 503 契约锁定（#1140，PR #1285）、切换 PC 端推理失败回滚已启动语音服务（PR #1289）。
- 视觉/相机修复批次：拍照等待新图改名字差异判定修并行空超时（#1282，PR #1310）、拍照等新图超时兜底返回空串不再静默用旧图（#1026，PR #1245）、detect_colors 接线 detect_all 单次 imread 多色共享（#1028，PR #1244）、拍照最新图选择器收敛唯一实现（#1029，PR #1243）、camera load() 对畸形数据拒载不裸抛（#1039，PR #1273）、homography 固化「无对角点即拒绝」契约（#1295，PR #1309）。
- 前端/GUI 修复批次：/api/images 路径穿越封堵（#1064，PR #1246）、颜色标定采样/删样本 500 修复（#1159，PR #1160）、路由契约测试补齐三条件注册域（#1132，PR #1172）、首页四处 async 失败显式提示（#1077，PR #1235）、EaiBoxPanel 异步失败提示与部署轮询接入 SerialPoller（#1085/#1086，PR #1231/#1234）、LogViewer 有界渲染与 live 缓冲软上限（#1078，PR #1238）、四处会话手写轮询统一 SerialPoller（#1079，PR #1237）、ImagePreview 全量 i18n（#1083，PR #1232）、前端一次性提示定时器抽共用工具（#1080/#1163，PR #1200）、保存拍照区点位后刷新观测站位（#1087，PR #1268）、SpeechServicePanel 启动禁用改用 saved 推理位置（#1081，PR #1271）、删除 /eai_box/status 旧裸输出兼容分支（#1067，PR #1269）、后台任务异常接入日志体系（#1066，PR #1249）。
- 仿真修复批次：set_block_pose 拖拽翻倒方块保持翻倒姿态（#1091，PR #1284）、randomize_layout 散摆排除托盘板占用区（#1093，PR #1280）、_is_edge_missing 删裸 msedge 分支（#1095，PR #1261）、拖拽写入零穿透（#1092，PR #1194）、randomize/reset 补场景锁检查（#1108，PR #1220）、相机盒四元数补 rz 对齐 Python RPY Z-Y-X 序（#1113，PR #1224）、PT 出图链 HDR 中间缓冲与 R8 粗糙度通道（#1110/#1112，PR #1198）、面板安装参数按变更分组发送（#1106，PR #1214）、reset 保持当前工具头安装参数（#1165，PR #1174）、仿真 TCP 服务端 close 竞态与异常外泄收口（#1100/#1096/#1104，PR #1188/#1179）、两 TCP 服务端骨架收敛 TcpLineServer（#1101，PR #1219）、程序纹理冷成本预热移出 CAPTURE 超时窗口（#1177，PR #1306）、固定 PT 灯顺序修复橙黄串色（#948，PR #954）、yaw 动画最短时长兑现总墙钟合同（#953，PR #966）。
- 测试硬化批次：fake 契约漂移修复（#1125/#1124/#1126/#1127/#1130/#1129，PR #1191/#1192/#1210/#1223/#1226/#1189）、假绿断言修复（#1131/#1134/#1135/#1133/#1136/#1141/#1145/#1148/#1149/#1150/#1119/#1111，PR #1187/#1190/#1230/#1186/#1169/#1247/#1212/#1213/#1201/#1204/#1206/#1215）、testkit 收敛（#1143/#1120/#1114/#1297/#1122/#1121，PR #1167/#1207/#1229/#1308/#1208/#1197）、语音并行测试等状态就绪收敛共享 wait_until（#1116，PR #1218）、e2e 装配闭环对齐生产口径（#1144/#1146/#1147/#1014/#1157/#949，PR #1173）、KWS 唤醒测试守卫粒度收窄（#1139，PR #1251）、程序纹理冷成本（#1177，PR #1306）、net 假 TCP 服务端助手收敛 testkit（#1297，PR #1308）。

## [0.9.0] - 2026-08-26

### Added
- 插拔式模块化架构里程碑落地（常开指导 #680）：依赖方向收敛——键公式/数学/常量下沉 `robot_protocol`（issue #678/#679，PR #716）；camera 能力独立成 `camera/` 模块，vision↔calibration 双向交叉收敛（issue #717，PR #722）；vision/calibration 各拆多子包（issue #720，PR #726/#730）。
- 标定会话拆分与动作序列引擎迁移（issue #672，PR #702/#703/#705）：homography/plane/verticality/placement 四会话迁序列引擎；SweepPointScanner 独立 scanner.py、PlaneSampleCollector 独立 collector.py（issue #841/#842，PR #858/#859）；补偿 session.py 拆分 models.py + report.py（issue #840，PR #860）；补偿会话 `_place_one` 拆 PlaceBlockFlow 协作者（issue #783，PR #833）。
- 统一运动控制 hub（issue #667，PR #706/#707/#708）：homography/plane 会话迁入 hub、三会话迁入 + gate 退役 + 断线自动释放，debug 页接入。
- 仿真拟真渲染（issue #835，PR #836/#848）：路径追踪出图引擎 + 程序纹理体系；双光源模型（环境×腕部正交）+ 畸变 GLSL 后处理与面板调参（issue #795，PR #810）；WebGL 渲染、材质/光影/DO_00 联动（PR #761/#762/#764/#765/#767，sim→building PR #782/#821）；面板预览专用渲染器 + 帧端点入线程池（issue #642，PR #643）。双光源渲染成对同步真机相机模型（issue #640，PR #641）。
- 多高度全局相机模型（issue #590，PR #591）：一次标定 + 逐检测 Z 解算任意块高；相机任意高度拍照取世界坐标调研（issue #567，PR #571）。
- 标定能力批次：畸变三级开关 + 可辨识性闸（issue #670，PR #674）、光心归中 + 大覆盖可变长宽比扫点（issue #670，PR #677）、测量归中精拍接入双拍模式（issue #673，PR #710）、平面标定高度全触摸化（issue #660/#661，PR #666）、垂直度页压点撤销与已落盘数据可删（issue #647，PR #650）。
- 补偿与抓放批次：补偿估计算法可插拔缝——组合式估计器、统一入账回执、schema v8（issue #566，PR #577）；几何疑似整体拒学 + 自适应幅值门三道闸（issue #547，PR #570）；抓取 rz 锁定与尖点标定整体下线（issue #648，ADR 0022，PR #655）；抓取恢复规范角就近对正 + 杯尖偏心双触测量（issue #658，ADR 0023，PR #665）。
- 配置与探活骨架插拔化：runtime_config 配置项注册表化（issue #813，PR #825）、health 探活描述符注册表化（issue #814）/SpeechEndpoints 下沉 net/（issue #815，PR #826）、连接生命周期值对象化（issue #776，PR #828）、TCP 行客户端接口化（issue #774，PR #779）。
- 航点名单一来源下沉 `robot/waypoint.py` 常量（issue #578，PR #608）并全仓符号化（PR #609–#619/#625）。
- 随仓库 git hooks（.githooks/）与新建 worktree 自动 codegraph 索引（PR #847）；第三方许可清单 Apache-2.0（PR #852/#723）。
- 测试并行效率改造（PR #906，issue #901–#904）：webgl_gpu 串行组前排、GPU 出图测试装配共享 + marker 注册、sleep 纪律收编 wait_until、pytest-testmon 本地选测；pt_renderer 提 module 级共享渲染器全量墙钟 -31%（issue #889，PR #890）。
- 测试插拔化解锁批次（issue #685 系列）：agent 域（#803/#809）、vision 后端接口化（#804/#807）、speech 域（#790/#797/#799/#801）、部署器构造注入（#805/#808）、gui 状态面板接口化（#788/#793）、放置会话收尾（#791/#792）、sim 运动锁接口化（#811/#812）；共享替身收敛为模块级 testkit（issue #682，PR #696）。

### Changed
- 补偿会话迁序列引擎 + 测试解锁 48 处（issue #781，PR #787）；homography start 运动建立失败对称清理会话（issue #758，PR #822）；board_anchor 未建档框角槽加载崩溃修复（issue #849，PR #850）。
- 仿真器结构重组（PR #880–#884）：web/app.py 拆 web/routes/ 路由子包（issue #868）、world 坐标变换抽 coords.py 纯函数模块（issue #869）、robot_server 命令分发表收敛（issue #870）、app.js 泵音独立件 pump_audio.js（issue #871）、app.js 控制器分区 + PanelState（issue #872）。
- gui 结构收敛（issue #838/#839，PR #856/#857）：log_* 五件收编 logs/ 子包、speech_* 五件收编 ops/speech/ 子包；休眠 Socket 事件退役、probe/ssh 组合根注入化（issue #789，PR #834）。
- 移除自动灯光控制仅前端手动开关（issue #794，PR #798）；删除兼容代码批次：放置补偿 v1–v7 兼容（issue #569，PR #588）、旧扁平颜色档案兼容分支（issue #585，PR #597）、runtime_config/motion 旧配置兼容（issue #581–#583，PR #600）、强制挡位默认兼容（issue #587，PR #598）、aubo_smoke_server 退役（PR #698）。
- CI 增量 diff 基准与纯文档 push 不再全量重跑（issue #865，PR #866）；uv 缓存预热仅 uv.lock 变更触发（PR #806）；webgl 协议测试脱离 playwright（issue #824，PR #823）。
- 文档与纪律批次：插拔式模块化技术方案与 AGENTS.md 条目（issue #680，PR #671）、模块设计规范与测试规范落档（issue #688，PR #688）、架构改进盘点与路线图（issue #837/#819，PR #820）、误差修正体系文档校对（PR #676）、issue 生命周期规则入档（PR #719/#721）、开发日志与 AGENTS.md 同步修订。

### Fixed
- 标定与测量修复批次：九点标定自动步长全方向解算 + 块感知动态覆盖（issue #771，PR #772）、抬高档步长档首实测 + 角点实拍验证（issue #773，PR #778）、扫点可达性预检（issue #632，PR #633）、质量闸阈值随图宽换算（issue #644，PR #645）、单目估高改掩码像素面积口径（issue #639，PR #646）、网络扫点游标闩锁（issue #652，PR #654）、相机标定参考位姿对齐归中扫点基准（issue #784，PR #786）。
- 补偿修复批次：失效经验入账/建档按作废清零再绑（issue #659，PR #663）、yaw 首样本门豁免（issue #662，PR #664）、板跟随成功后的旧基准放置 yaw 一致性守卫（issue #656，PR #657）、抓放高度补 #590 语义（issue #636，PR #638）。
- 仿真修复批次：相机分辨率对齐真机 VM（issue #640，PR #641）、面板预览渲染（issue #642，PR #643）、.gitignore build/ 误伤 vendor npm 源码（issue #851，PR #863）、plane↔homography 循环 import（issue #853，PR #864）、e2e 并发时序（issue #733，PR #885）。
- 部署修复：bridge_dist 内联 _WsLogPushSink 升级对齐新版（issue #800，PR #832）、日志推送 sink next_entry 硬化（issue #831，PR #876）、存量格式债务清零（issue #830，PR #874）。

## [0.8.2] - 2026-08-23

### Added
- 任务二观测站位配置产品化（issue #550，PR #557）：观测站位清单从代码常量迁移为 `runtime_config/observation_stations.json` 配置，主观察位挂子观察点、标定属主/检测类别派生；VisualSearcher 改从配置读取搜索站位；内设点位删除防护（退役 4 个斜采样位、内设点位只可清除示教、子点位引用删除保护）；新增观测站位三端点与 `/waypoints/clear`；前端校核页新增「任务二观测站位」分组。
- 仿真器托盘移动/旋转时板上接触方块刚体随动（issue #549，PR #558）：托盘拖动平移与旋转时，接触方块按刚体变换随动（原子到位、无过程动画）。
- 仿真器面板旋转步进过程动画（issue #553 / spec #561，PR #563）：`rotate_yaw` 后端分步真实推进（恒角速度 90°/s + 0.15s 下限、打断续转），tray/block/card 统一路径，响应加 `interrupted` 字段。
- CI 新增 uv 依赖缓存预热 workflow（PR #559/#560）。

### Changed
- 环境配置备份与相机参数更新（PR #548）：更新机器人/视觉主机地址、调整相机偏移参数，新增 `.env.save` 备份。
- delegated-implement 技能措辞修正（PR #551/#554）。
- AGENTS.md 开发日志内容描述修正（PR #556）。

### Fixed
- CI 配置文件中的重复状态消息修复（PR #559/#560）。

## [0.8.1] - 2026-08-19

### Added
- 仿真相机安装参数补第六自由度 rz——绕法兰安装轴的物理安装转角（issue #533，PR #544）：外参解算启用 RPY 第三角，simulator.yaml/配置/面板滑块/快照与 rx/ry 全链同构；吸盘为回转体不加 rz（ADR 0018 修订裁决）。
- 仿真相机支持镜头畸变参数（issue #504，PR #534）。
- 布局持久化：多份任意命名布局存档，启动自动恢复 last 布局（issue #507，PR #510）。
- 仿真器面板体验批次（issue #503，PR #505）：相机钉顶、方块按面着色、吸盘按钮与工作音、隐形围栏、点选扶正/yaw 步进、拖拽钳制镜像。
- robot_protocol.pose 新增四元数→旋转矩阵原语（issue #526，PR #529，随 sim→building 同步 PR #532 入 building）。

### Changed
- 吸盘改泵开关模型：GRIP=开泵/RELEASE=关泵，持续判定自动吸附（issue #508，PR #509）。
- simulator 结构重构批次（issue #526/#527/#530，PR #529/#531/#542）：断开 world↔renderer 循环依赖与 world→camera 数学错位、CARD_* 常量下沉 entities；顶层 16 文件按领域下沉 config/world/render/motion/net/store 六子包；删除全部门面 re-export。
- 测试目录三块重组：tests_simulator 并入 tests/，按 src 三大顶层包分块（issue #528，PR #536）；CI 重构为 Agent Python/前端、仿真 Python/前端四 job。
- CI 移除 sim 分支的持续集成触发器（PR #545）。
- 清理 hardware_refs 过时颜色检测结果与脚本（PR #501）。
- 工程技能与文档：delegated-implement 技能简化（PR #511/#539）、git worktree 统一到 .agents/worktree（PR #540/#541）、release-version Closes 策略明确（PR #502）、README/AGENTS.md 更新（PR #512/#513）。

### Fixed
- 逐像素深度缓冲遮挡判定，修复法兰偏转下渲染丢面问题（issue #494，PR #498）。
- 近裁剪面逐角裁剪替代整面剔除，修复大角度下工作台渲染丢失（issue #499，PR #500）。

## [0.8.0] - 2026-08-18

### Added
- 全量仿真（simulator 长线，PR #434）：仿真世界模型与坐标骨架（issue #403）、仿真机械臂/视觉 TCP 服务（issue #405/#406）、服务端针孔透视渲染器（issue #404）、仿真 Web 面板（issue #407）、CLI 一键启动与端到端装配联调测试骨架（issue #408/#409）；simulator 提升为与 Agent 并列的顶层包（PR #433）。
- mujoco 全 3D 刚体动力学重构、添加碰撞体积（issue #444，PR #470）：PhysicsWorld/PhysicsTicker 引擎封装、实体 3D 化与 Plate 一等实体、工具头与弹簧引擎化、吸取/放置引擎化（weld 约束 + 自由落体）、运动碰撞钳制与超限阈值配置、ADR 0019。
- 仿真面板能力批次（PR #495/#489）：面板内部视图 GET /api/panel/view 引擎真值直喂前端、删除 app.js 平行世界模型（issue #482，PR #484）；运动执行器 motion_executor.py 抽取、TCP 服务端切薄 adapter（issue #481，PR #483）；SimWorld 重物化能力与 reset 复用（issue #485，PR #486）；面板交互纯逻辑抽层 panel_logic.js + node 单测基建（issue #487，PR #488，修复 #443 拖拽 z 回归）；机械臂控制按钮与场景锁定键（issue #457，PR #490）；工具头安装参数（相机/吸盘）实时调节机制（issue #469，PR #491）。
- 中立协议底座 robot_protocol（issue #448/#449，PR #454）：Agent 与 Simulator 共享的线路协议原语（RobotPose、四元数/RPY 姿态数学、SpeedGear 五挡速度表），sim 独立启动入口 embodied-sim。
- 架构深化批次（PR #435/#438，13 个 issue + 2 衍生小票）：位姿数学单点化（issue #369/#385/#386）、板变换施加器与全板观测编排单点化（issue #368/#388）、持久化拆装单点化（issue #374/#399）、语音域收编（issue #370/#410）、任务状态结构化事件 TaskActivity 取代 GUI 中文文案正则解析（issue #371/#393）、board-follow 接缝擦净（issue #378/#390）、workspace 建图键统一英文（issue #391）、HomographyCatalog 进程内单点 + 订阅机制（issue #375/#401）、异步连接生命周期共用基件与指数退避 Backoff（issue #376/#420）、compensation 会话状态收编与 view 纯函数化（issue #379/#423）、浅模块处置 transform 内联消灭（issue #380/#424）、env_edit 共享函数（issue #373/#383）、eligible_stations 收编（issue #372/#394）、任务注册表 + health 探活注入化（issue #377/#398）。
- 测试套件提速全 6 阶段（issue #354，PR #367）：共享 SSLContext HTTP 客户端工厂、ColorDetector.detect_all 回归提速与结果文件缓存、KWS 引擎 4 桶共享、replay fake 收编、残留 sleep 事件同步化、LM Studio 在线用例文件锁串行；全量 61.5s → 离线 ~35-40s。
- 工具头安装几何参数化与投影圆吸附判定（issue #456，PR #468）。
- CI 覆盖仿真测试（issue #492，PR #493）：触发分支加 sim、python job 纳入 tests_simulator、新建 panel node 单测 job。
- serial-issues 串行 issue 流水线技能（PR #382/#430）与架构深化批次传承 handoff 文档（PR #431）。

### Changed
- CI 治理（issue #346/#347/#349）：根治偶发 HTTP 测试失败、PR-only 触发、前后端路径过滤、收窄 Python 触发条件、显式 4 worker、关闭 uv 下载缓存 prune-cache。
- 移除旧入口 embodied-agent sim 薄转发（issue #453，PR #464），仿真器改用独立入口 embodied-sim。
- robot/pose.py 任务域内容归置到 placement_math.py（issue #452，PR #459）。
- 文档与纪律：AGENTS.md 提交纪律更新（PR #442/#447/#460/#478）、新增 completed 标签与 Closes 策略（PR #458/#463）、修正 simulator 复用表述（PR #450）、CLAUDE.md 引用 AGENTS.md（PR #461）、添加 types-psutil 依赖（PR #455）、.gitignore 补充 .dsh（PR #446/#462）。

### Fixed
- 仿真拖拽期间冻结快照应用消除闪动（issue #437，PR #440）。
- 托盘尺寸修正与面板拖拽、任务卡方向修复（issue #441，PR #445）。
- tests_simulator 适配 building 接口变更（PR #451）。

### Removed
- 删除 tools/place_verify 损坏工具及清单条目（issue #419，PR #428）。
- 删除 eai_diag 和 replay_parser 工具及其文档（PR #436）。

## [0.7.0] - 2026-08-12

### Added
- 语音播报与运动解耦（issue #340/#343，PR #344，ADR 0015）：拆碎复述为总起句+步首预告，Announcer 播报唯一入口。
- 反应式视觉搜索与建图简化（issue #341，PR #342，ADR 0014）：出视野搜索恢复回放、槽侧单站位一帧建档、块侧建图退役。
- 补偿会话开局全板观测建档（issue #331，PR #338）。
- 会话内自动板跟随与仅中心全板观测（issue #331 切片 4/5，PR #336）。
- 学习入账改用实测放置位姿并落盘全角度样本（issue #331 切片 3，PR #335）。
- 工具系推压补偿按实际法兰 yaw 泛化 XY 经验（issue #328，PR #329）。
- 前端业务测试体系（issue #326，PR #327）。

### Changed
- 补偿 yaw 并单层共享估计器，schema v6（issue #331 切片 2，PR #333）。
- ΔT_mean 折算迁移退出生产热路（issue #331 切片 1，PR #334）。
- 误差模型所有权重排共识落盘：ADR 0013 + 任务二权威文档 + CONTEXT 术语（issue #331，PR #332）。
- `.claude/scratch` 加入 .gitignore；CLAUDE.md 内容增强。

### Fixed
- 排除集随 M 修复（issue #331 切片 4/5，PR #336）。

## [0.6.4] - 2026-08-10

### Added
- 统一服务健康监控与有界退出（issue #322）：SerialPoller 失败退避、可取消串行轮询、监控生命周期归组合根。

### Changed
- ruff format 收敛仓库既有格式漂移（issue #322）。
- 全局隔离 OS 同名环境变量，消除手写清单重复（issue #322）。
- 文档整理：根 AGENTS.md 渐进式瘦身、specs 目录定位为文件溢出口、四份悬空冻结文档归档、新增误差修正链总览。

### Fixed
- 修复推理位置联动与持久化、跨路由草稿保留、EAI 语音服务单活强制（issue #237 系列）。
- 修复盒端固定语音素材路径，增加 decoder 哈希门禁（issue #237）。
- 更新语音服务地址和推理位置配置（issue #237）。
- 阻断 TCP 通信失败请求雪崩，deadline 全链路与显式连接状态机。
- SerialPoller 失败退避默认生效与测试中文化。

## [0.6.3] - 2026-08-09

### Added
- 新增 Pull Request 模板（PR #319）。

### Changed
- 任务二工作区 aggregate 收编 WorldState 与板跟随提交顺序（issue #311，PR #317）。
- 落槽测量收编进 VisionService，补偿会话退出 concrete backend（issue #310，PR #314）。
- `.env` 更新收编为事务型配置管家 ConfigCommitter（issue #309，PR #313）。
- 补偿经验状态收编为事务型管家 module CompensationExperience（issue #308，PR #312）。
- 修正 CONTEXT.md 标定根目录为 `runtime_config/`（对齐 ADR 0004，PR #307）。

### Fixed
- 修复 issue 298 点位快捷前往与置顶（PR #318）。

## [0.6.2] - 2026-08-09

### Added
- 托盘整板位姿在线跟随与校正参数同步（issue #273，PR #289）：开局对齐 + 局中跟随，板移动/旋转时自动估计刚体变换并同步建图先验、补偿经验与放置 yaw，全板观测消歧与诚实中止。
- 工具刚体标定与抓取杯尖补偿（issue #291，PR #292）：垂直度会话升级为工具刚体标定，尖点标定解出法兰系杯尖向量，anchor 写图用锚点四元数补偿，任意法兰姿态抓取精确对中。
- 首页实时任务图片预览（issue #294，PR #296）：任务视觉图片实时展示、检测框与标签样式、活动状态显示、组装指令与小动作文本本地化（含 #300/#302/#303/#304 GUI 修复批次）。
- N 点标定安全取消（issue #276，PR #287）：扫点会话支持安全取消并同步文档。
- 无吸盘 IO 模拟版 Lua 脚本与 robot_replay 回放演示工具（issue #293，PR #293）。

### Changed
- 校准与放置架构升级（PR #288，含 issue #282/#283/#284/#285）：`_atomic_write` 四份收编为共享 `atomic_io`、抓取角回归收尾期只算一次、补偿经验状态类型化与默认层晋升收敛、放置位姿校正栈收敛注入、会话状态机测试下沉到 agent 层。
- ruff 检查范围与目标版本调整，requires-python 升至 3.13，全量格式重排（issue #274，PR #280）。

### Fixed
- 补偿会话同色排除回归恢复（issue #291，PR #292）：会话内私有排除集恢复「就近已放置排除」语义并补回归测试。
- 清空经验不再静默重置通道启停（issue #281，PR #288）。
- 扫点全部完成后「已扫完请 finish」提示不可达（issue #286，PR #288）。
- 拍照预览偶发黑屏/裁切，预览图片原子发布（PR #304）。
- 检测结果处理颜色回退机制与活动状态正确传递（PR #300/#302/#303）。
- 更新机器人和视觉系统主机地址，调整抓取稳定时间。
- 更新语音指令分类器判断规则，修正任务一与复位描述表述。
- 修正 CalibrationNotReadyError 文档格式与标定状态描述的列表格式。

## [0.6.1] - 2026-08-07

### Added
- 补偿会话严格守卫（同色多候选歧义即失败、托盘位置容差、框角一致性拒学）。
- 补偿经验 XY/yaw 通道级独立启停（schema v3），v1/v2 旧经验加载自动备份清零。
- 补偿会话完成态 dismiss 出口与跨会话续学。
- 会话结构化报告页内展示与验证 verdict A/B 对比。
- 生产侧托盘选中位置偏离建图先验告警（#272，在线跟随见 #273）。
- 补偿会话整轮 0 有效样本时写 warning 日志并在页面醒目提示（目标区托盘未就位/源区无块防呆，#277）。

### Fixed
- 修复放置自动补偿 yaw 补偿施加方向反转（世界系施加取代法兰局部最右乘），学习闭环不再发散（#272）。
- 修复补偿估计器把修正增量当绝对读数导致的稳态半偏置静差（积分式递推）。

## [0.6.0] - 2026-08-06

### Added
- 新增放置自动补偿校正（issue #265）：全局层 + 按托盘残差层的双层递推经验 + 六块双模式标定会话，CLI 与 GUI 全栈（PR #266）。
- 新增吸盘垂直度标定会话全栈：垂直度测量与标定 + CLI + GUI 页面（issue #268）。
- 抓取就近对正与垂直度校正在位姿合成中的应用（issue #268）。
- KWS 唤醒词测试样本入库（git-lfs 追踪）并补充模型获取说明（kws/README.md，PR #271）。
- tests/speech 共享测试 fixture（conftest：dummy_speech_config + engine_env，PR #271）。

### Changed
- 放置补偿 yaw 误差口径重定义为块-框相对角，schema v2 自动失效旧经验并增强回归诊断与日志观测性（issue #268）。
- 意图分类提示词拓展口语触发词（"帮我看看周围有什么东西"等），拓展小模型业务边界（PR #271）。
- pytest 并发进程数 6 → 8（PR #271）。

### Fixed
- 修复盒子端回声抑制漂移：播放完成后追加 VAD 抑制窗口（issue #237 bug 2）。
- 修复机械臂探活连续失败判离线，消除"能重连但不响应"时状态条假绿。
- 修正 waypoint 文件位置与释放稳定时间参数。
- 修复 ai_live 冒烟测试被模块级图片 skipif 连坐的问题：纯文本意图用例此前从未真实运行，改用入库测试集照片与回放管线真实触发文本后恢复守卫（PR #271）。

### Removed
- 移除 AUBO PE 逐轮抓取放置程序及其注释版（PR #267）。
- 移除 Handoff 视觉/执行误差线文档。
- 移除最小 TCP 客户端示例代码。
- 删除不再需要的环境配置文件 .env.save。
- 删除零调用者的兼容 shim（migrate_calibration_storage）与配套迁移测试（PR #271）。
- 删除已无消费方的死 API（detect_pixels / load_thresholds / average_detections）与死函数（compose_place_corrections）及背书测试（PR #271）。
- 删除永远跳过的 test_integration_real.py（数据目录缺失 + 恒等点对恒真断言，PR #271）。

## [0.5.0] - 2026-08-05

### Added
- 新增视觉误差分析工具 `vision_error`：自一致性多点采样测量与离线 A/B 重算 + CLI（issue #255/#257）。
- 新增放置后复检测量工具 `place-verify`：放置后复检与执行端误差量化（issue #258）。
- 建立版本管理工作流（ADR-0010）：`main` 打正式 tag、`building` 预发布标签、hatch-vcs 动态版本。
- 新增 ASR 调试音频转储取证开关 `AUBO_SPEECH_DEBUG_DUMP_DIR`（issue #237）。

### Changed
- 前端环境面板跟随语音推理位置同步更新（issue #237）。
- 正方形规范角估计器消灭 w/h 跳变；place-verify 位置先验消歧 + 抓取角记录 + yaw 新口径（issue #260/#261）。
- 记录夹持偏置 90° 翻转根因与视觉/执行误差线排查文档。

### Fixed
- 修复 AI 盒子语音服务并存导致的互斥冲突（issue #237）。
- 机械臂独占锁收敛到写端点，修复只读轮询 409（PR #247）。

### Removed
- 完全废弃 openWakeWord（issue #248）。
- 废弃 aubo TCP 的 HOME 死码并同步命令表/ADR（issue #238）。
- 删除任务二识别调试前端页面与后端链路（issue #240）。
- 删除 backup_plans 与 distributed protocol（PR #253）。

## [0.4.1] - 2026-08-05

### Fixed
- 修复 `loop_dump` 文件名并行竞态（issue #241）。
- 修复 `test_health_not_ready` 与真实模型环境不一致的问题（issue #241）。

## [0.4.0] - 2026-08-04

### Added
- 放置校正异常线降级为纯警告，样本入库不再受 10 mm / 5° 硬限制（issue #239）。

### Changed
- 唤醒引擎配置迁移到 KWS（盒子端语音与关键词唤醒后续修复）。

## [0.3.0-exp] - 2026-08-04

### Added
- 新增盒子端语音推理模式：唤醒/VAD/ASR/TTS 全部在 AI 盒子 CPU 运行，PC 仅作为客户端（issue #231）。
- CLI 部署脚本支持 `speech` 目标与模型增量同步。

### Changed
- 盒子端推理相关文档、部署指南、AGENTS 说明同步更新。

## [0.2.5] - 2026-08-04

### Added
- 新增业务运动档案（business motion profiles）与配置面板重排。
- 新增 N 点标定目录（homography catalog）与标定层管理。
- 新增放置校正 V2 流程与 Vision 后端接缝（opencv/vm 可切换）。
- 新增装配位置先验（assembly position prior）与 GUI 路由适配器重构。

### Changed
- 场景描述超过 40 字不再静默截断（issue #213）。
- 废弃旧 `实测数据/` 目录并清理文档引用。

### Fixed
- 复位与 EAI_BOX 下拉菜单等前端问题修复。

## [0.2.1] - 2026-07-31

### Changed
- 机械臂运动命令统一支持可选速度挡位字段，抓放动作按三档收口。
- Lua 脚本改名为 `robot_tcp_server` 并兼容挡位字段空白。
- 同步脚本改名、robot 模块文件结构与抓放签名文档。

## [0.2.0] - 2026-07-31

### Added
- 新增九点自动扫点标定（nine-point auto sweep）。
- 标定页增加机械臂移动面板。

### Changed
- 抓放高度改为由 `anchor_z` 驱动，增加 Z 预检与 `movel` 直线接近（issue #125 撞机修复）。
- 软限制统一为单一规则；移除旧的 nudge limit 逻辑。
- Homography 使用颜色档案进行标定。

### Fixed
- 修复机器人连接 bug。
- 修复 pytest-xdist 默认并行配置问题。

## [0.1.1] - 2026-07-31

### Changed
- 架构深化：任务取消机制收口为 `CancellationGuard`，统一取消双机制。
- 收口 Web 可见性接缝：`read_pose` 静默 + `VisibilityPolicy` 裁决。

## [0.1.0] - 2026-07-31

### Added
- 初始可运行版本：语音/视觉/机械臂基础业务管线、VM/aubo 冒烟服务雏形、TCP 行客户端、Web GUI 等。

### Fixed
- 修复 VM 冒烟服务资源缺失与 ruff 清理问题。
- 修复探活锁竞争导致的运动中断连问题。
- 修复日志可见性与 `eai_bridge` 崩溃异常捕获问题。
