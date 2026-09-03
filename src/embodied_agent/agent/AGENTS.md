# Agent 编排层（src/embodied_agent/agent/）

**定位**：Agent 编排层 = 薄状态机（orchestrator）+ 任务对象（tasks/）。编排层只做事件分发、状态迁移、任务启停；任务流程本体在任务对象里，业务功能在 robot/vision/ai/speech 各服务对象包内。

## 文件地图

- `orchestrator.py` — `AgentOrchestrator`：状态机核心（IDLE/WAITING/EXECUTING_*/ERROR/ALL_DONE），语音/文字事件分发，任务启动/停止/复位；配置热应用统一由顶层 `ConfigCommitter` 负责（[`../config_committer.py`](../config_committer.py)）。对外只读观测面（issue #803）：`current_task`（当前运行任务 asyncio.Task，只读、外部禁止 cancel）、`completed_tasks`（本轮完成 name 实时快照）、`mark_task_done(name)`（完成登记，测试/运维观测辅助，生产路径仅 `_run_task` 调用）
- `context.py` — `AgentContext`：组合根装配的核心服务束，传给 orchestrator 与任务协调者；`CancellationGuard`（协作式中止，任务对象构造期注入同一实例）、`TaskCancelledError`。高度域组合根接线（#1364 唯一组合点 = cli.py）：`heights`（BlockHeightService）/`height_builder`（BlockHeightCatalogBuilder）/`explorer`（ObservationExplorer）三字段由组合根注入——正式任务二（registry 工厂）、GUI API、Orchestrator 共享同一实例，None=未接线、registry 工厂显式报错不兜底
- `workspace.py` — `AssemblyWorkspace`：任务二台面模型 aggregate，统一拥有方块-槽位固连关系/占用/建图先验/框角建档/托盘基线/板位姿跟随裁决与提交顺序（方法清单见「任务二工作区 aggregate」）；单一事实源 = `BlockOnSlotRelation` 关系 + 托盘基线——占用/配对/排除集/已放置清单全部从关系派生，`tray_slot_state` 三态（UNKNOWN/EMPTY/OCCUPIED）纯派生不存第二份（issue #1333 grilling 4/7；`record_placement` 已删除，落槽走 `record_block_on_slot`）；`VisionService` 只观测，不持有本状态（issue #311）。`WorkspaceObject.constellation_key` 是英文缝键（"T_RED" 式），键公式单点在 `robot_protocol.workspace_keys.constellation_key`（issue #678）；`BoardFollowTrigger`/`BoardAbortReason` 是触发/中止原因词枚举（字面量即日志文本）
- `observation/` — 观察域子包（issue #1333/#1331）：`models.py`（探索状态域与物块实体身份不可变值对象：`TrackState`/`BlockCandidateObservation`/`BlockObservation`/`BlockTrack`/`ObservationAmbiguity`/`ObservationTransition`/`BlockAssociationResult`/`RelationState`/`BlockOnSlotRelation`/`RegionStatus`/`SemanticRegionBinding`/`ExplorationFailure`/`ExplorationSnapshot`/`SceneClassification` 及公开查询 `binding_for`/`entities_for`/`relations_for`/`block_for`/`active_blocks`/`track_for`——import vision 契约，不做 I/O；依赖单向 agent → vision）；`sites.py`（观察点配置唯一真实实现，schema v2 平铺 sites 落 `runtime_config/observation_sites.json`：`ObservationSiteStore` 文件 backed + v1 `observation_stations.json` 启动自动升级【删除时限：随 W3b 退役观察点旧实现一并删】+ `sites_for(role)` enabled/priority 过滤 + `eligible_waypoints` 站位过滤纪律公共函数 + `OBSERVATION_SITES_CONFIG_ITEM` 配置项描述符）；`assessment.py`（单帧区域评估与统一场景归类，纯函数域不 I/O，拆开「物理类型解释」与「跨帧身份关联」（issue #1331 W3）：`classify_scene_candidates(snapshot, context)` 板先归类产出 `CandidateClassification`（六槽 slots + `BlockCandidateObservation` 块候选 + 结构化歧义 + 板先拟合变换，九色统一消费世界系候选、不造像素块）、`finalize_scene_classification` 合并 `BlockAssociationResult` 与板事件产出 `SceneClassification`（含 ambiguities/transitions）、`assess_tray_area`/`assess_block_area`/`assess_task_card` 区域评估、`board_transform_from_anchors` 混合锚点包装——复用 `estimate_board_transform` 不复制拟合数学；板解释失败（锚点不足/拟合失败）时槽色候选不进独立块候选、以结构化歧义上报（#1331 §七.6 不猜测，防幽灵实体）；判据常量未校准待 #1351 实测）；`association.py`（同色全局一对一物块关联纯算法，`associate_block_candidates` 返回确认观测/歧义/事件/下一版轨迹四件，数学已冻结只消费；固连轨迹 `last_center_xy_m` 存板归一化坐标、板基准不可用时固连块显著位移判歧义不判 moved，#1331 §3/§七.6）；`explorer.py`（ObservationExplorer 运行时区域探索唯一 I/O 编排者：`discover` 按优先级遍历观察点找到可确认语义区即返回【移动→采帧→空帧原地复拍一次→单帧评估，按语义角色会话累计失败计数默认上限 3】、`survey` 遍历该角色全部有效观察点依靠全局关联合并同一物理实体【失败只统计采集链路异常，观察管线错误直接上抛】、`observe_at_current` 单帧完整观察管线【采帧→导出 context→候选归类(板先)→全局关联→workspace 提交→更新轨迹→发布，会话实例轨迹跨观察位延续】、`capture_at_current` 只采原始帧低层入口、`invalidate` 区域级失效、`invalidate_instances` 局部实例失效【只结束指定轨迹】、`snapshot` 会话快照查询；一局一个 session_id 隐式重置，帧与快照共享单调递增 revision 序列；workspace 提交统一经 `apply_observation_transitions` 帧级原子入口（先验证全部事件 → board_moved 复用 commit_board_follow → moved 固连块转 ANOMALOUS → 失败不半更新且 explorer 显式抛错不更新轨迹不发布该帧，issue #1357/#1331 整线评审 Standards-P1））
- `height/` — 高度领域子包（issue #1340/#1359/#1361）：`models.py`（高度来源数据契约唯一定义处：`HeightSourceMode` 两态/`HeightRecordState` 三态/`ManualHeightProfile`/`BlockHeightRecord`/`ManualHeightConsumption`/会话与步骤快照/`ResolvedBlockHeight`/`HeightSourceChange`，全不可变、Mapping 只读、共享 `utc_now_iso`）+ `profile.py`（`ManualHeightProfileStore` 人工高度档案，落 `runtime_config/assembly/manual_block_heights.json`：九色严格校验/原子写/revision 冲突报错 + `MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM` 配置项描述符）+ `service.py`（`BlockHeightService` 本局高度唯一状态拥有者：会话启停/模式切换【空闲立即生效、步骤中 pending、重申当前模式取消 pending】/视觉记录与失效/`resolve_height`/`record_manual_consumption`【MANUAL 逐实例消费登记，任务报告口径，按 instance_id 覆盖保留最后一次】/`bind_to_observation` 动作高度唯一换算）+ `commands.py`（本地确定性高度命令解析，#1363）+ `builder.py`（`BlockHeightCatalogBuilder` 开局建档与按需补测 I/O 编排：survey 扫描全部 block_area 观察点 → 逐实例 `measure_instance` 建档 → 消费 #1331 轨迹事件失效 → `ensure_instance` 抓取前补测；只编排不持有会话状态，`HeightBuildReport` 建档汇总）；与 `observation/`（探索状态域）边界：height 消费其 ObservationTransition/实例身份，不持有探索状态
- `state.py` — `AgentState` 枚举
- `registry.py` — 任务注册表（issue #398）：`TaskSpec`（name/executing_state/fuzzy_keywords/start_asset/factory）+ `TASK_SPECS`（顺序即 fuzzy 匹配顺序）；orchestrator 的执行状态集/意图分支/ALL_DONE 判定与 intent 的任务关键词全部从本表派生，加新任务 = 任务类 + 本表一行。`_make_task2` 只消费 ctx 注入的 explorer/heights/height_builder（#1364 组合根收敛，不自建读盘实例）。防循环 import：本模块可 import tasks，tasks 不得 import 本模块
- `intent.py` — 意图判断：大模型 `judge_intent` → `fuzzy_match` 关键词兜底（FUZZY_RULES 顺序：stop > reset > 任务关键词——任务关键词由 registry 提供）
- `evidence.py` — `EvidenceStore`：证据落盘 `data/evidence/`（任务卡原图、AI 原始响应、装配 JSON、任务报告、高度来源快照 `height_catalog_*.json` 与高度来源变更 `height_source_changes_*.json`，#1364：`save_height_catalog(session_id, snapshot)` / `save_height_source_changes(session_id, changes)` 消费 HeightSessionSnapshot / HeightSourceChange 值对象）
- `protocols.py` — `SpeechProtocol`/`AnnouncerProtocol`/`GuiProtocol`/`LoggerProtocol`（structural typing，避免导入环）；`GuiProtocol.push_activity(TaskActivity)` 是任务二结构化事件的唯一推送缝（issue #393）
- `tasks/base.py` — `BaseTask` 抽象基类（`start() -> bool`）；运动语义和点位缺失恢复由具体 motion flow 提供
- `tasks/task_activity.py` — `TaskActivity`/`TaskActivityKind`（issue #393）：任务二对外可见活动的结构化事件（kind/step/total/中文颜色/reason/abort_reason），单一事实源——`announcement_text()` 渲染播报文案（逐字锁定，回放 e2e spoken 断言为行为锁），`payload()` 供 GUI 投影；叶模块零 src 依赖（protocols 仅 TYPE_CHECKING 引用，防导入环）
- `tasks/scene_task.py` — 任务一 `SceneRecognitionTask`（name="task1"）：拍照 → 场景识别 → 播报；构造签名 `(ctx, cancel)`，取消检查点走注入守卫
- `tasks/assembly/` — 任务二装配域子包：`task.py`（`AssemblyTaskRunner` 编排）、`step.py`（`AssemblyStepExecutor` 单步深模块）两件内聚（`prior.py` 建档已随 #1333 W3b-B2 退役）。子包零 registry 引用，对 tasks 顶层的运行时依赖仅限 `base`/`task_activity`；兄弟模块 `board_follow` 仅 TYPE_CHECKING 引用（装配由 registry 工厂显式注入），运行时无反向边
- `tasks/assembly/task.py` — 任务二 `AssemblyTaskRunner`（name="task2"）：解析指令 → announce 总起句（与托盘区探索 bootstrap 并行，issue #340）→ 高度会话 + 开局建档（#1340 §7：`start_session` 冻结人工档案 revision；MULTIVIEW 模式 `height_builder.build()` 逐实例建档，不完整不连坐——缺档步骤抓取前补测过高度来源闸）→ 逐条抓放（步首预告 + `begin_step`/`execute(height_snapshot=…)`/`end_step` 步级快照 try/finally，#1340 §五.4 运动中不切换）→ 报告（含每实例最终高度来源/状态/测量 revision + 人工配置 `manual_profile_revision` + MANUAL 逐实例消费【来源=manual/值/人工配置 revision】+ `height_mode` 取 end_session 时刻最终模式【#1364 收口 #1362 P2 评审遗留：局中语音切换过模式的会话报告如实反映最终状态】+ 高度来源快照随证据落盘 `save_height_catalog`，#1340 W6/§11）→ `end_session` finally 收口；全部对外可见状态经 `_emit_activity` 发 TaskActivity 事件，播报文案由事件渲染、GUI 投影消费同一事件；单条驱动入口 `execute_one(task, total, *, motion, session_id)` 公开（issue #803，测试/运维直调，需先 `start_session`；生产路径仅 `start()` 内部调用）；构造签名 `(ctx, cancel, *, explorer, board_follow=None, heights, height_builder)`——registry 工厂 `_make_task2` 生产恒接线（explorer/board_follow/heights/height_builder 全由组合根构造注入 ctx 后消费，#1364 组合根收敛）
- `tasks/assembly/step.py` — `AssemblyStepExecutor`：单条装配深模块（目标定位 → 源块定位 → 抓取 → 携带复核 → 放置 → 复检确认），正式任务二单步业务；高度链路（#1340 H5/#1362，逐步默认多目测高与 `step-temp-*` 临时实例已退役）：`execute(task, *, motion, session_id, height_snapshot)` 消费任务层步首冻结的 `StepHeightSnapshot`（运动中不切换），源块经 `_locate_source_instance`（#1331 单帧定位唯一实例，零/多候选 = BLOCK_NOT_FOUND）+ `_resolve_source_measurement`（快照 `resolve_height` → 缺档 MULTIVIEW 调 Builder `ensure_instance` 补测且结果只作本步前置数据不回写快照，MANUAL 缺档/补测失败 = HEIGHT_UNRESOLVED 两态互不兜底；MANUAL 解析命中即 `record_manual_consumption` 逐实例消费登记）→ `bind_to_observation` 动作换算（顶面 = 支撑面接触高度 + 块高：自由块 `table_plane_touch_z`、槽内承载块 `slot_floor_touch_z`）；叠放 `_resolve_support_measurement`（承载必须已确认落槽 + 当前单帧重观测位置，TARGET_UNRESOLVED 不叠放，完整编排归 C2 #1367）；携带中目标重观测 `_reobserve_carried_target`（#1340 §六.2/§六.5：放置前目标侧单帧复核托盘/承载位置与携带状态，不重测高度，不可解释 = 安全失败不放置）；槽侧链路（#1333 W3b v2 + #1331 W6/#1358）：`_locate_tray`/`_confirm_placement` 均调 `explorer.observe_at_current` 走完整观察管线并只消费发布快照——同色候选择主（先验最近，无先验且候选不唯一 = TRAY_POSE_UNCERTAIN）→ `workspace.follow_trigger` 三信号判定 → 无触发直用观测、有触发交 `BoardPoseFollower.resolve_from_classification` 单口裁决（板跟随须在观测坐标上拟合整板刚体，见 `_follower_classification`）；复检四档按 `PlacementConfirmation` 收口（单帧板状态检查不触发方块高度双目重测）；`AssemblyStepResult` 失败判定 = `failure is not None`；构造窄依赖 `(robot, vision, workspace, log, cancel, *, sites, explorer, heights, height_builder, config=None, follower=None)`（multiview 已退役——多目测量与观察点序列只由 Builder 持有），未接线边界由显式参数守卫（issue #429）。抓放目标高度组装经 `VisionService.build_pick_target` / `build_place_in_slot_target` / `build_place_on_block_target` 单点（issue #637：本模块零取数）；观察位跳过阈值常量为公开 `OBS_SKIP_TOLERANCE_M`（issue #803，测试 import 用）
- `tasks/board_follow.py` — `BoardPoseFollower`：板位姿目标槽裁决适配器（issue #273/#311，#1333 v2 收缩 + #1331 §6/#1357 收缩）：**不再自建原始候选锚点**（`_nearest_anchors` 已删除），入口唯一 `resolve_from_classification(target_color, *, classification)` 消费已经「板先拟合」的 `SceneClassification`（分类槽观测集即板锚点与同色候选集）→ `workspace.follow_board` 单口裁决；结果类型唯一（`BoardAdjudication`）；采图编排归观察域 explorer（唯一采图入口 = `VisionService.capture_observation`），本对象只做分类透传与触发信号复用；构造窄依赖仅 `workspace`（issue #429）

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

- 台面模型统一由 `workspace.py` 的 `AssemblyWorkspace` 拥有：`record_block_on_slot` / `mark_relation_anomalous` / `relation_for_block` / `relations_for_slot` / `tray_slot_state`（三态派生）/ `record_tray_baseline` / `publish_exploration` / `current_exploration` / `observation_context`（一次性导出不可变 `SceneAssessmentContext`，评估函数不接收可变 workspace 对象，issue #1331 W3）/ `apply_observation_transitions`（帧级原子提交唯一入口：一整帧 transition 元组为提交单位，先验证全部事件 → board_moved 复用 commit_board_follow → moved 固连块转 ANOMALOUS → 失败不半更新，issue #1331 §5/#1357）/ `is_tray_occupied` / `placement_of` / `placed_exclusions` / `placed_blocks`（旧四查询从固连关系+基线派生，对外签名与语义不变，issue #1333）/ `record_mapping` / `prior_positions` / `align_at_game_start` / `follow_trigger` / `follow_board` / `commit_board_follow`；板跟随时基线槽位随 M 变换（排除圆心 = CONFIRMED 关系对应基线槽坐标，板动自动跟随），已确认放置块以仅中心进全板观测（ADR 0013）；`reset_game` 清空关系/实例色/基线/探索快照 + 既有全部
- `VisionService` 只观测、不持有任务状态；调用方显式传入 `hint_xy`（建图先验）与 `exclude_near`（已放置排除集）
- `BoardPoseFollower.resolve_from_classification(...)` 是板位姿触发后目标槽裁决的唯一入口：触发信号由 step.py `_locate_tray` 先行 `workspace.follow_trigger(...)` 三信号判定，触发后 follower 恒返回 `BoardAdjudication`（`FOLLOW`/`ABORT` + 目标托盘对象 + `BoardAbortReason` 原因词，无「无触发返回 None」路径）；裁决与提交顺序归 `AssemblyWorkspace`

### 任务二装配先验（explorer bootstrap，#1333 W3b v2）

- 托盘基线先验 = `ObservationExplorer.discover(required_role="tray_area", stage="assembly_bootstrap")` 区域探索建立（无条件执行，issue #340 与总起句播报并行）：探索未确认 = 安全失败（`AREA_EXPLORATION_FAILED`），不回退旧 waypoint、不猜区域、不执行抓放；探索快照经 `workspace.record_tray_baseline(snapshot)` 写入工作区
- 槽位/框角建档与板块先验随探索帧归类写入工作区；块侧不建图（块乱动是常态，每次抓取现拍现找）；旧 `capture_positions` 建图分支与 `AssemblyPositionPriorBuilder` 建档已随 #1333 W3b 退役
- 板位姿锚点对齐 = `workspace.align_at_game_start()`（纯比对无运动无拍照，开局重摆板时补偿经验先对齐再生产）
- 站位过滤纪律（无效示教位姿跳过 + 20mm 内重复去重 + 跳过日志回调）由 `sites.eligible_waypoints()` 公共函数统一执行（全仓库唯一实现，issue #394）；detects 类别过滤已随 v1 站位链退役，由 `sites_for(role)` 候选角色过滤承担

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
