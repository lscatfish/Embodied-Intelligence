# Agent 编排层（src/embodied_agent/agent/）

**定位**：Agent 编排层 = 薄状态机（orchestrator）+ 任务对象（tasks/）。编排层只做事件分发、状态迁移、任务启停；任务流程本体在任务对象里，业务功能在 robot/vision/ai/speech 各服务对象包内。

## 文件地图

- `orchestrator.py` — `AgentOrchestrator`：状态机核心（IDLE/WAITING/EXECUTING_*/ERROR/ALL_DONE），语音/文字事件分发，任务启动/停止/复位；配置热应用统一由顶层 `ConfigCommitter` 负责（[`../config_committer.py`](../config_committer.py)）。对外只读观测面（issue #803）：`current_task`（当前运行任务 asyncio.Task，只读、外部禁止 cancel）、`completed_tasks`（本轮完成 name 实时快照）、`mark_task_done(name)`（完成登记，测试/运维观测辅助，生产路径仅 `_run_task` 调用）。ERROR 停留（工包 F，#1815）：`HaltRequired`（先于通用 Exception 捕获）/持块态异常/持块态 False 返回进 ERROR——不自动复位、保留 `active_task`、闩 `agent` 运动枢纽；停止路径遇 `requires_reset` 同通道停留（程序取消不等价机械急停）；显式复位只消费 `reset_checked` 回执（`commands_completed=True` 才清闩回 IDLE，断线/失败/重连未再复位均保持 ERROR）；ERROR 态语音/文字通道同开复位入口（stop 受理但保持停留）
- `context.py` — `AgentContext`：组合根装配的核心服务束，传给 orchestrator 与任务协调者；`CancellationGuard`（协作式中止，任务对象构造期注入同一实例）、`TaskCancelledError`
- `workspace.py` — `AssemblyWorkspace`：任务二台面模型 aggregate，统一拥有已放置/占用/建图先验/框角建档/板位姿跟随裁决与提交顺序（方法清单见「任务二工作区 aggregate」）；`VisionService` 只观测，不持有本状态（issue #311）。`WorkspaceObject.constellation_key` 是英文缝键（"T_RED" 式），键公式单点在 `robot_protocol.workspace_keys.constellation_key`（issue #678）；`BoardFollowTrigger`/`BoardAbortReason` 是触发/中止原因词枚举（字面量即日志文本）。**ADR 0030-5 所见优先**：`follow_board` 遇目标槽无建图先验时，若全板变换已重建且候选唯一则直接采信该候选为该槽（`board_follow_trust_observed`，终结 2026-09-24 实机「紫槽搜索找到却因无先验中止」的反例）；多候选才 ABORT(NO_PRIOR) 跳过该步（不停机）
- `state.py` — `AgentState` 枚举
- `registry.py` — 任务注册表（issue #398）：`TaskSpec`（name/executing_state/fuzzy_keywords/start_asset/factory）+ `TASK_SPECS`（顺序即 fuzzy 匹配顺序）；orchestrator 的执行状态集/意图分支/ALL_DONE 判定与 intent 的任务关键词全部从本表派生，加新任务 = 任务类 + 本表一行。防循环 import：本模块可 import tasks，tasks 不得 import 本模块
- `intent.py` — 意图判断：大模型 `judge_intent` → `fuzzy_match` 关键词兜底（FUZZY_RULES 顺序：stop > reset > 任务关键词——任务关键词由 registry 提供）
- `evidence.py` — `EvidenceStore`：证据落盘 `data/evidence/`（任务卡原图、AI 原始响应、装配 JSON、任务报告）；全部方法 async，I/O 经 asyncio.to_thread 封装（禁止事件循环内阻塞），错误原样报告
- `protocols.py` — `SpeechProtocol`/`AnnouncerProtocol`/`GuiProtocol`/`LoggerProtocol`（structural typing，避免导入环）；`GuiProtocol.push_activity(TaskActivity)` 是任务二结构化事件的唯一推送缝（issue #393）
- `tasks/base.py` — `BaseTask` 抽象基类（`start() -> bool`）；运动语义和点位缺失恢复由具体 motion flow 提供。工包 F（#1815）：`HaltRequired`（任务须 ERROR 停留的异常，orchestrator 只 import BaseTask 即可捕获，不被迫 import具体 step）与只读派生属性 `automatic_recovery_allowed`（缺省 True，是否允许无持块自动收尾）/`requires_reset`（缺省 False，是否须显式复位才可继续）
- `tasks/task_activity.py` — `TaskActivity`/`TaskActivityKind`（issue #393）：任务二对外可见活动的结构化事件（kind/step/total/block_color/target_kind/target_color/reason/abort_reason，issue #1809 目标字段迁移自 tray_color），单一事实源——`announcement_text()` 渲染播报文案（逐字锁定，回放 e2e spoken 断言为行为锁），`payload()` 供 GUI 投影；`TaskActivityKind` 含 task_partial/task_failed/recovery_started/completed/halted 完整词表（F 票消费恢复事件，本票不消费）；叶模块零 src 依赖（protocols 仅 TYPE_CHECKING 引用，防导入环）
- `tasks/scene_task.py` — 任务一 `SceneRecognitionTask`（name="task1"）：拍照 → 场景识别 → 播报；构造签名 `(ctx, cancel)`，取消检查点走注入守卫
- `tasks/assembly/` — 任务二装配域子包：`task.py`（`AssemblyTaskRunner` 编排）、`step.py`（`AssemblyStepExecutor` 调度入口）、`models.py`（步骤状态/结果模型）、`sequence.py`（tray/stack 显式动作序列）、`recovery.py`（`AssemblyRecovery` 恢复协调，工包 F #1815）、`prior.py`（`AssemblyPositionPriorBuilder` 建档）、`report.py`（`StepOutcome`/`summarize_steps`/`TaskRunReport` 整卡报告纯函数）七件内聚。子包零 registry 引用，对 tasks 顶层的运行时依赖仅限 `base`/`task_activity`，兄弟模块（board_follow/visual_search）仅 TYPE_CHECKING 引用；tasks 顶层兄弟模块（observation_stations/visual_search/board_follow）→ `assembly.prior` 是唯一运行时反向边，运行时无环
- `tasks/assembly/models.py` — 步骤状态模型（工包 E，#1814）：`AssemblyPhase`（before_pick/pick_in_progress/carried/place_in_progress/released/rechecked 六态，命令视角非吸盘传感器）、`AssemblyStepState`（序列唯一数据载体：geometry/双 selection/support_record/origin/carried_orientation/phase/outcome + 工包 F 的 recheck_measurement/recovery 留痕）、`PickOrigin`（唯一持有 C 的 `OriginReference`，颜色/位置/角度/图像全 property 派生，禁止第二份赋值）；恢复域类型（工包 F #1815）：`RecoveryDisposition`（returned/not_picked/released_at_target/failed/halted 五态处置——「已脱离工具」与「装配合格」不合并；failed = 恢复穷尽/证据不足记失败继续整卡，ADR 0030，halted 只剩硬故障/在途物理安全域）与 `RecoveryOutcome`（处置+原因+图像证据）；`PlacementConfirmation`/`AssemblyStepFailure`/`AssemblyStepResult` 结果三类型自 step.py 迁入（step re-export 保持 import 路径；result 带 `state` 回填字段供深查取 phase/origin/recheck）；零 I/O 叶模块
- `tasks/assembly/sequence.py` — tray/stack 两类显式动作序列与薄驱动（工包 E，#1814）：tray = 资源预检→槽定位/原板跟随→源定位/归中→记 origin→pick→原入槽 place→S+H 复检→提交槽关系（`confirm_support`）；stack = 资源预检→抓取前承载现拍确认→源定位→pick→持块再测承载（现拍确认未被移动）→定向 place（`place_on_block`）→回目标区观察位→S+2H 复检→提交叠放关系（`record_stack`）。动作间数据全部显式传 `AssemblyStepState`（放置后复检测量留痕 `recheck_measurement`，工包 F 深查落点证据）；源缺失复用 VisualSearcher 站点遍历后按 TaskGeometry 表面口径重定位（不退回面积估高）；承载定位不传 exclude_near（要找的就是已放置块）；异常包装 `AssemblySequenceError`（state/phase 留痕）上抛——持块中承载失守以 phase=carried 中止整卡（恢复归 `AssemblyRecovery`）；观察位选择/goto/跳过收敛为模块级公共函数（`resolve_obs_station`/`obs_move_for`/`goto_observation`，恢复协调复用同一事实源）；槽色 hint 辅助亦在本模块（旧 VM 路径委托同一实现）。**ADR 0030 复检契约**（2026-09-24 行为对齐）：tray 动作 7 / stack 动作 8 复检 `angle_out_of_tolerance` = **歪块记完成**（实测姿态写入 + `skewed_block_accepted` 留痕，位置在中心门内）；`position_out_of_tolerance`/`out_of_footprint` 与无落点证据同走 PLACEMENT_FAILED 记 failed 不停机；stack 动作 6 承载再测只把「角度超门」当合法（歪承载经 `support_footprint` 实测角进入叠放对齐），位置超差/未检出才抛序列异常
- `tasks/assembly/recovery.py` — `AssemblyRecovery` 恢复协调服务（工包 F，#1815）：任务二持块异常原位归还与恢复失败停留的唯一协调者，窄依赖 robot/vision/log/cancel（+可选 measurement 归中复检同形入口、stations 子观察点遍历），不复制几何/运动数学——原位/携带判定归 C 的 `inspect_source_origin`/`inspect_carried_block`，归还运动归 `Task2Motion.return_to_source`（目标 = 源顶 T+H 不减 press、原始源角、origin 原始 xy），归还复检走 C 的表面测量。窄依赖含 workspace（首选观察位与序列同源解析）。确定流程：触发异常的原始因（RobotCommandError/ConnectionError/GeometryChangedError，`is_hard_fault` 沿 cause 链识别）或抓/放在途（pick/place_in_progress）一律 halted 不移动放回——在途位置未知不存在可证明安全的自动放回；原位检查从本步观察站位起（preferred/缺省主位，复用 sequence 公共函数）、blocked/unknown 均可试子点复核；original_present→not_picked（不释放不再抓）；empty+携带双帧基线证据才归还，复检通过才 returned（不触碰修正）；blocked/unknown 子点耗尽即 **failed 记失败继续整卡**（ADR 0030：业务路径不停机，保留吸盘待复位）；released 深查区分仍持有（转归还）/已脱离有落点证据（released_at_target 保持占用不二次触碰）/无证据或携带无法确认（failed）——**halted 只剩硬故障（未连接/命令异常）与抓放在途（位置未知）物理安全域**；落点证据失败集 `LANDING_EVIDENCE_FAILURES`（position_out_of_tolerance/out_of_footprint）公开供 task 层免深查直记；用户 stop 经 checkpoint 原样上抛不再派运动
- `tasks/assembly/task.py` — 任务二 `AssemblyTaskRunner`（name="task2"）：解析指令 → announce 总起句（与建图并行，issue #340）→ 逐条抓放（步首预告）→ 整卡报告；全部对外可见状态经 `_emit_activity` 发 TaskActivity 事件，播报文案由事件渲染、GUI 投影消费同一事件；单条驱动入口 `execute_one(task, total, *, motion)` 公开（issue #803，返回 `StepOutcome`，测试/运维直调；生产路径仅 `start()` 内部调用）；整卡结果由唯一纯函数 `summarize_steps` 汇总（issue #1809），`start() -> bool` 仅全成功返回 True，部分/零成功播报差异文案；中途异常/取消写已有 step 记录及未执行尾部（blocked）后原样上抛，报告 I/O 失败只记录不触发复位；本局任务几何 `geometry_snapshot()` 冻结一次逐步共享（execute_one 直调惰性补冻结，等高不可用保持 None）；资源态失败（重复源/承载未验证/占用/不可见）归 blocked 静默留痕、严重失败（复检失败/叠放接线不可用）归 failed；恢复挂接（工包 F #1815 + ADR 0030）：持块/在途序列异常交 `AssemblyRecovery` 一次（原始因为硬故障——运动/通信/几何——时不进恢复运动直接 HaltRequired；**before_pick 业务异常（归中失败/找槽异常等）记 `sequence_error_before_pick` failed 继续整卡**，无持块自动复位安全，不再中止整卡）、halted 抛 `HaltRequired` 进 ERROR 停留（仅硬故障/物理安全域）、returned/not_picked/failed 本步 failed 留痕独立步骤继续；等高路径 PLACEMENT_FAILED 深查**只对无落点证据（not_detected）触发**（层判别自 2026-09-24 起只作诊断证据、不再产生失败类别）——位置超差/足迹越界免深查直记 `released_at_target`（ADR 0030-2：旧顺序 unknown 分支先于落点证据判断是 2026-09-24 实机五次停机的直接上游）；深查已证 released_at_target 时 STEP_FAILED 播报 reason 分化 `placement_failed_released`（总评审 F3：文案点明已脱离吸盘，不误导排查）；取消发生在序列在途时 phase 同样留痕（总评审 F1：本步 state 由 task 层构造传入执行器，取消上抛前落最近步状态——在途 stop 据此 requires_reset 转 ERROR 停留不自动释放）；`automatic_recovery_allowed`/`requires_reset` 只按最近执行步 StepState 派生（恢复结论优先、否则 phase：持块/在途/去向不明不允许自动收尾）；构造签名 `(ctx, cancel, *, board_follow=None, visual_search=None, measurement=None, recovery=None)`——registry 工厂生产恒接线（归中双拍 `CenteredMeasurement` #673 与恢复协调共享同一实例，总评审 F2：归还复检与步级复检同口径），None = 未接线旧行为边界
- `tasks/assembly/step.py` — `AssemblyStepExecutor`：单步调度入口（工包 E 起构造 `AssemblyStepState` 驱动 `AssemblySequence`）；等高接线齐备（`vision.surface_tasks_available()` + 归中测量接线）走显式序列（含定向叠放），不可用时 tray 目标走 `_execute_tray_legacy`（VM 六色 N+0 兼容路径，行为与既往一致、含 phase 维护与 attempted 预记）、block 目标显式 failed（`surface_backend_unavailable`，替代 issue #1809 短路标记，不发起运动不冒充成功）；现拍找不到（块/槽出视野）先走视觉搜索恢复（issue #341）再谈失败；`AssemblyStepResult` 失败判定 = `failure is not None`；构造窄依赖 `(robot, vision, workspace, log, cancel, *, config=None, follower=None, searcher=None, measurement=None)`，未接线边界由显式参数守卫（issue #429）。三处测量（找块/找槽/复检确认）接线 `measurement`（`CenteredMeasurement`，issue #673 期 5）统一走归中双拍：开关 `task_optical_centering_enabled` 热读、默认开——开=粗拍→归中→精拍精度优先，关=竞速单拍；粗拍选择失败透传现有失败路径，精拍丢目标显式报错不静默回退，None = 单拍旧行为边界。抓放目标高度组装经 `VisionService.build_pick_target` / `build_place_target` 单点（issue #637：全触摸链 z 语义下沉视觉服务，本模块零取数）；叠放目标经 `build_stack_target`（等高无需 carried 高度）；观察位跳过阈值常量为公开 `OBS_SKIP_TOLERANCE_M`（issue #803，测试 import 用，定义收敛 sequence.py）
- `tasks/assembly/prior.py` — `AssemblyPositionPriorBuilder` + `MappingStation`：槽位 constellation 建档深模块，唯一公开入口 `build(tasks, *, motion, stations=None)`——建档机制见「任务二装配位置先验」；构造窄依赖 `(robot, vision, workspace, log, cancel)`；`eligible_stations()` 是站位过滤公共函数（detects 类别过滤/未示教跳过/重复去重，跳过日志经 `on_skip` 回调注入，issue #394），建档与视觉搜索共用；站位清单是 runtime_config 配置（见 `observation_stations.py`），建档仍只取目标区主观察位（`DEFAULT_TRAY_MAPPING_STATION`）
- `tasks/assembly/report.py` — `StepOutcome`（单步五态 completed/skipped/failed/blocked/unresolved + seq/source/target/reason/dependency_seq/recovery/geometry_fingerprint/image_evidence）+ `summarize_steps`（整卡唯一汇总纯函数）+ `TaskRunReport`（COMPLETED / COMPLETED_WITH_SKIPS / FAILED 三态，completed/uncompleted 派生）；叶模块零 I/O、零 src 依赖，GUI/任务/报告落盘一律消费同一实现（issue #1809）
- `tasks/observation_stations.py` — `ObservationStationStore`（文件 backed 观测站位仓库，issue #550）：任务二站位清单配置化为 `runtime_config/observation_stations.json`——2 个固定主观察位（source/target 两区）各挂 0~N 个子观察点（子点位 = waypoints.json 点位名）；子点位标定属主/检测类别从所属区主观察位派生（配置文件不存这两个字段）；`StationProvider` Protocol 是 visual_search 与测试 fake 的共同接缝；`AREA_MAIN_STATIONS` 是区定义常量单一事实来源；`sub_station_name`/`sub_station_note` 是子观察点自动命名/默认中文名单一事实来源（issue #618，消费方与测试一律经公式引用，公式锁在 `tests/embodied_agent/agent/test_observation_stations.py`）；`OBSERVATION_STATIONS_CONFIG_ITEM` 现场配置项描述符（#813），组合根 `cli.runtime_config_items()` 装配
- `tasks/board_follow.py` — `BoardPoseFollower`：板位姿跟随薄协调层，观测编排单点在 `calibration/board/observation.py`（issue #388），本文件只做差异面注入薄调用 `observe_board_at(station)`（全六色/标定属主 waypoint/建图先验/已确认放置块/证据 stage）+ 两个裁决入口：`resolve(...)`（三信号触发，无触发零观测开销）、`resolve_recovery(...)`（视觉搜索后裁决，搜索本身就是触发，issue #341）；裁决与提交归 `AssemblyWorkspace`，两个入口直接透传 `BoardAdjudication`（结果类型唯一）；构造窄依赖 `(robot, vision, workspace)`；槽键（"T_<EN>"）→中文色的反向解析经 `robot_protocol.workspace_keys.tray_color_zh_from_key`
- `tasks/visual_search.py` — `VisualSearcher`：反应式视觉搜索（issue #341，ADR 0014），公开入口 `find_missing_block`（遍历源区站位找块，首命即停、找到即用不写模型）/ `reobserve_board(..., follower)`（遍历目标区站位拼 constellation，follower 由调用方显式传入，交 BoardPoseFollower 裁决）；搜索站位来自 runtime_config 配置（issue #550，构造期注入 `stations: StationProvider`，现场加站位不动代码）；空检出站位原地重拍一次（重拍间隔 `retry_delay_s` 构造参数，默认 1.0s）；搜索只在失败时触发；构造窄依赖 `(robot, vision, workspace, log, cancel, *, stations)`，不持有 follower（issue #429）

## 关键约定

### 调整任务流程 vs 加功能（任务书分工原则）

- **调整任务流程** = 改任务对象子类 `start()` 里的服务调用顺序（BaseTask 文档字符串原文：「调整任务逻辑 = 改子类 start() 的调用顺序；加功能 = 给服务对象加方法 + 在 start() 里插一行调用」）
- **新任务对象**：在 `tasks/` 下新建文件，继承 `BaseTask`，设 `name`；在 `tasks/__init__.py` 导出；`AgentState` 加执行中枚举值；在 `registry.py` 的 `TASK_SPECS` 加一行（executing_state/fuzzy_keywords/start_asset/factory）——orchestrator 的执行状态集、意图分支启动、完成标记与 ALL_DONE 判定、intent 的 fuzzy 关键词全部由注册表派生，不再各自特判（issue #398）
- **加功能**：给对应服务对象（robot/vision/ai/speech）加方法，任务对象只插一行调用

### 协作式中止/取消（双机制）

- `context.py` 的 `CancellationGuard` 独占 cancel flag：`checkpoint()` 被请求取消时抛 `TaskCancelledError`
- 任务对象必须在**每个服务调用之间**调 `guard.checkpoint()`——守卫经构造期注入，task1/task2 构造签名 `(ctx, cancel)` 与 `ctx.cancel` 共享同一实例（issue #429）
- 抢占侧由 orchestrator `_cancel_current_task()` 发 `request_cancel()` + `asyncio.Task.cancel()`；`_run_task` 统一 catch 两种异常。生命周期 `begin_task/end_task` 由 orchestrator 在启停/取消/恢复时调，任务对象不得自调

### 任务二工作区 aggregate（issue #311）

- 台面模型统一由 `workspace.py` 的 `AssemblyWorkspace` 拥有：`record_placement` / `is_tray_occupied` / `placement_of` / `placed_exclusions` / `placed_blocks` / `record_stack` / `confirm_support` / `support_for_color` / `is_support_occupied` / `is_block_consumed` / `support_hint` / `record_mapping` / `prior_positions` / `align_at_game_start` / `follow_trigger` / `follow_board` / `commit_board_follow` / `set_preferred_station` / `preferred_station`；板跟随时排除圆心随 M 变换，已确认放置块以仅中心进全板观测（ADR 0013）；`set_preferred_station` / `preferred_station` 为首选观察位（视觉搜索成功后记录、本局内存、新局 reset 清空，issue #341）
- 本局放置表两级确认语义（工包 E，#1814）：单表 `PlacementRecord`（源块色索引）——`xy_m` 非 None = 位置可信（排除集/板锚点派生，`placed_blocks` 排除被上层占用的底层）；`verified` 仅经 `confirm_support`（S+H 表面证据）升级、`support_for_color` 只认这一级（同色入槽旧 INDETERMINATE 不冒充承载）；`attempted` 即占用（释放尝试不当空位重放，`is_support_occupied`/`is_block_consumed` 消费）；板跟随时记录 `xy_m` 随 M 变换（承载 hint 同表同源）
- `VisionService` 只观测、不持有任务状态；调用方显式传入 `hint_xy`（建图先验）与 `exclude_near`（已放置排除集）
- `BoardPoseFollower.resolve(...)` 是板位姿跟随的唯一入口：无触发返回 `None`，触发后返回 `BoardAdjudication`（`FOLLOW`/`ABORT` + 目标托盘对象 + `BoardAbortReason` 原因词）；裁决与提交顺序归 `AssemblyWorkspace`

### 任务二装配位置先验

- `AssemblyTaskRunner` 仅在 `ctx.config.capture_positions == 3` 时调用 `AssemblyPositionPriorBuilder.build(tasks, motion=motion)`；它与总起句播报并行，播报由 Announcer 内部串行，业务代码不等待复述完成（issue #340）
- 建档 = 目标区主观察位一帧六槽同帧全检（issue #341，ADR 0014）：各槽位置 + 当帧框角直接写入工作区；块侧不建图（块乱动是常态，每次抓取现拍现找）
- 站位清单是 runtime_config 配置数据（issue #550，`observation_stations.json`）：建档只取 `DEFAULT_TRAY_MAPPING_STATION`（target 区主观察位）；反应式视觉搜索按配置遍历主观察位 + 子观察点。全局相机模型（#590）按拍照位姿精确吸收任意站位（同姿态纯 XY 平移）的平移；站位过滤纪律（detects 类别过滤、无效示教位姿跳过、20mm 内重复站位去重、跳过日志回调）由 `eligible_stations()` 公共函数统一执行（全仓库唯一实现，issue #394）
- 仅建档本局任务涉及的槽色；只有已有本地颜色档案的颜色可写入建档（OpenCV），VM 保留逐色检测。建档缺失不阻断正式装配
- 同色多候选唯一性守卫（#1864）：取距既有先验最近者；无先验又有多候选 → 该槽不写入（`mapping_ambiguous_slot` warning，诚实不猜），其余槽照常——取 `objects[0]`（面积最大）曾把空托盘阴影误检记成先验，引发整卡 position_deviation 中止

### 运动配置快照与严格边界

- `AgentContext.motion` 持有组合根注入的共享 `MotionManager`。任务对象不读取动作 ID、档案分配或配置 `revision`，只调用具体 flow 的业务语义方法
- `SceneRecognitionTask.start()` 创建一次 `Task1Motion`；`AssemblyTaskRunner.start()` 创建一次 `Task2Motion`，位置先验、逐条抓放和回原点复用同一对象，因此任务启动后冻结本轮不可变配置快照
- 停止、复位与异常恢复通过 `ctx.motion.recovery()`；tasks 不得直接调用 RobotService 的运动方法。`get_pose`、`probe`、`waypoint_readiness`、吸盘和光源等非运动读取/I/O 仍可按职责直接调用 RobotService

### 证据保存（任务书硬性要求）

- 大模型解析过程须以文本形式保存并带时间戳：`EvidenceStore` 落盘 `data/evidence/`（原图 `taskcard{1,2}_*.jpeg`、AI 原始响应 `ai_raw_*.txt`、装配指令 `assembly_*.json`、任务报告 `report_*.json`），每次写入立即落盘
- 新任务若调用大模型，必须对应 `ctx.evidence.save_ai_raw()` / `save_report()`

## 注意事项（改动影响面）

- `orchestrator.py` 是状态机核心：`_event_lock` 只做状态校验/迁移的短锁，**不得跨大模型调用/播报持有**（用 `_intent_busy` 标志防重入，保证停止路径始终可达；例外：停止/复位事务自身的播报打断与收口播报在锁内完成，见 `docs/design/07-agent.md` 停止与复位节）；改事件处理先想清楚持锁边界
- `context.py` 动 `AgentContext` 字段影响所有任务对象；动取消机制影响全部任务
- `intent.py` FUZZY_RULES 顺序敏感（"停止装配"须先命中 stop，"重新开始"须先命中 reset）：stop/reset 固定在前，任务关键词按 `registry.py` TASK_SPECS 顺序随后；给任务加关键词注意截胡
- `assembly/step.py` 是正式任务二单步业务，改动直接影响任务二装配链路
