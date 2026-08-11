# Agent 编排层（src/embodied_agent/agent/）

**定位**：Agent 编排层 = 薄状态机（orchestrator）+ 任务对象（tasks/）。编排层只做事件分发、状态迁移、任务启停；任务流程本体在任务对象里，业务功能在 robot/vision/ai/speech 各服务对象包内。

## 文件地图

- `orchestrator.py` — `AgentOrchestrator`：状态机核心（IDLE/WAITING/EXECUTING_*/ERROR/ALL_DONE），语音/文字事件分发，任务启动/停止/复位，配置热更新 `apply_config()`
- `context.py` — `AgentContext`（服务对象+运行时状态容器，包含 `MotionManager` 并注入任务对象）、`CancellationGuard`（协作式中止）、`TaskCancelledError`
- `workspace.py` — `AssemblyWorkspace`：任务二台面模型 aggregate，统一拥有已放置/占用/建图先验/框角建档/板位姿跟随裁决与提交顺序；`VisionService` 只观测，不持有本状态（issue #311）
- `state.py` — `AgentState` 枚举
- `intent.py` — 意图判断：大模型 `judge_intent` → `fuzzy_match` 关键词兜底（FUZZY_RULES 顺序有讲究：stop > reset > task1/task2）
- `evidence.py` — `EvidenceStore`：证据落盘 `data/evidence/`（任务卡原图、AI 原始响应、装配 JSON、任务报告）
- `protocols.py` — `SpeechProtocol`/`GuiProtocol`/`LoggerProtocol`（structural typing，避免导入环）
- `tasks/base.py` — `BaseTask` 抽象基类（`start() -> bool`）；运动语义和点位缺失恢复由具体 motion flow 提供
- `tasks/scene_task.py` — 任务一 `SceneRecognitionTask`（name="task1"）：拍照 → 场景识别 → 播报
- `tasks/assembly_task.py` — 任务二 `AssemblyTaskRunner`（name="task2"）：解析指令 → create_task 后台复述（与可选位置先验建立重叠，进循环前收口，issue #189） → 逐条抓放 → 报告
- `tasks/assembly_position_prior.py` — `AssemblyPositionPriorBuilder` + `MappingStation`：装配位置先验深模块，唯一公开入口 `build(tasks, *, motion, stations=None)`（`motion` 为流程绑定的运动语义对象，采样移动经其 `sample_source_prior`/`sample_target_prior` 执行；`stations` 缺省用 `DEFAULT_MAPPING_STATIONS`，同标定属主站位经观察位 XY 补偿复用标定层）；为同色多候选排序建立可选基坐标提示，不参与颜色检测、Homography、候选过滤或颜色完整性判断
- `tasks/assembly_step.py` — `AssemblyStepExecutor`：单条装配深模块（定位 → 板位姿跟随单口裁决 → 抓放 → 确认），正式任务二单步业务
- `tasks/board_follow.py` — `BoardPoseFollower`：板位姿跟随薄协调层，唯一公开入口 `resolve(...)`，无触发信号零观测开销，触发后编排全板观测（含已放块仅中心观测点）并交 `AssemblyWorkspace` 裁决

## 关键约定

### 调整任务流程 vs 加功能（任务书分工原则）

- **调整任务流程** = 改任务对象子类 `start()` 里的服务调用顺序（BaseTask 文档字符串原文：「调整任务逻辑 = 改子类 start() 的调用顺序；加功能 = 给服务对象加方法 + 在 start() 里插一行调用」）
- **新任务对象**：在 `tasks/` 下新建文件，继承 `BaseTask`，设 `name`；在 `tasks/__init__.py` 导出；在 orchestrator 注册：`_EXECUTING_STATES` 加状态、`AgentState` 加枚举值、`_on_asr` 意图分支里 `_start_task(新任务, 新状态)`，并在 `intent.py` FUZZY_RULES 加关键词；`_run_task` 按 `task.name` 标完成（task1/task2 写完成标记，其余走 `_finish_task`）
- **加功能**：给对应服务对象（robot/vision/ai/speech）加方法，任务对象只插一行调用

### 协作式中止/取消（双机制）

- `context.py` 的 `CancellationGuard` 独占 cancel flag：`checkpoint()` 被请求取消时抛 `TaskCancelledError`
- 任务对象必须在**每个服务调用之间**调 `ctx.check_cancel()`（AgentContext 委托 guard；现有任务均已逐点插入）
- 抢占侧由 orchestrator `_cancel_current_task()` 发 `request_cancel()` + `asyncio.Task.cancel()`；`_run_task` 统一 catch 两种异常。生命周期 `begin_task/end_task` 由 orchestrator 在启停/取消/恢复时调，任务对象不得自调

### 任务二工作区 aggregate（issue #311）

- 台面模型统一由 `workspace.py` 的 `AssemblyWorkspace` 拥有：`record_placement` / `is_tray_occupied` / `placement_of` / `placed_exclusions` / `placed_blocks` / `record_mapping` / `prior_positions` / `align_at_game_start` / `follow_trigger` / `follow_board` / `commit_board_follow`；板跟随时排除圆心随 M 变换，已确认放置块以仅中心进全板观测（ADR 0013）。
- `VisionService` 只观测、不持有任务状态；调用方显式传入 `hint_xy`（建图先验）与 `exclude_near`（已放置排除集）。
- `BoardPoseFollower.resolve(...)` 是板位姿跟随的唯一入口：无触发返回 `None`，触发后返回 `FOLLOW`/`ABORT` + 目标托盘 + 原因；裁决与提交顺序归 `AssemblyWorkspace`。

### 任务二装配位置先验

- `AssemblyTaskRunner` 仅在 `CAPTURE_POSITIONS=3` 时调用 `AssemblyPositionPriorBuilder.build(tasks, motion=motion, stations=...)`；它与复述并行，进入逐条抓放前仍会等待复述完成。
- 构建器按 `MappingStation` 站位列表遍历；默认 `DEFAULT_MAPPING_STATIONS` 与现行 3 点采样行为一致（source_area_obs/left/right、target_area_obs/left/right）。同标定属主站位经观察位 XY 补偿复用标定层；无效示教位姿跳过，20 mm 内重复站位去重，距首个有效样本超过 50 mm 的发散样本拒绝。
- 仅采样本次任务涉及的颜色。OpenCV 每个有效站位同帧多色检测，且只有已有本地颜色档案的颜色可写入先验；VM 保留逐色检测，视 VisionMaster 内部标定经验为有效。
- 样本不足、先验缺失或颜色未标定均只跳过该颜色先验，不阻断正式装配。正式检测、标定、候选过滤与颜色完整性策略保持不变。

### 运动配置快照与严格边界

- `AgentContext.motion` 持有组合根注入的共享 `MotionManager`。任务对象不读取动作 ID、档案分配或配置 `revision`，只调用具体 flow 的业务语义方法。
- `SceneRecognitionTask.start()` 创建一次 `Task1Motion`；`AssemblyTaskRunner.start()` 创建一次 `Task2Motion`，位置先验、逐条抓放和回原点复用同一对象，因此任务启动后冻结本轮不可变配置快照。
- 停止、复位与异常恢复通过 `ctx.motion.recovery()`；tasks 不得直接调用 RobotService 的运动方法。`get_pose`、`probe`、`waypoint_readiness`、吸盘和光源等非运动读取/I/O 仍可按职责直接调用 RobotService。

### 证据保存（任务书硬性要求）

- 大模型解析过程须以文本形式保存并带时间戳：`EvidenceStore` 落盘 `data/evidence/`（原图 `taskcard{1,2}_*.jpeg`、AI 原始响应 `ai_raw_*.txt`、装配指令 `assembly_*.json`、任务报告 `report_*.json`），每次写入立即落盘
- 新任务若调用大模型，必须对应 `ctx.evidence.save_ai_raw()` / `save_report()`

## 注意事项（改动影响面）

- `orchestrator.py` 是状态机核心：`_event_lock` 只做状态校验/迁移的短锁，**不得跨大模型调用/播报持有**（用 `_intent_busy` 标志防重入，保证停止路径始终可达）；改事件处理先想清楚持锁边界
- `context.py` 动 `AgentContext` 字段影响所有任务对象；动取消机制影响全部任务
- `intent.py` FUZZY_RULES 顺序敏感（"停止装配"须先命中 stop，"重新开始"须先命中 reset），加关键词注意截胡
- `assembly_step.py` 是正式任务二单步业务，改动直接影响任务二装配链路
