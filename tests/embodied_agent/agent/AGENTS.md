# tests/embodied_agent/agent/ — Agent 编排与核心服务对象测试 + 共享 testkit

覆盖编排流程与接线锁、装配任务（建档/视觉搜索/步序/测量归中）、运动枢纽/配置/业务流、
机械臂客户端与服务、配置事务与持久化、航点/workspace。L0（纯数学：整板位姿/放置合成/光心归中原语）
与 L1（服务对象 + 只伪造 I/O 的 fake）混合；mock 栈 happy path 已上移 e2e/ L2 联动，
本目录保留取消/异常/停止等快速失败路径与单元语义。

## 文件词典

- `__init__.py` — 包标记
- `fixtures/` — 持久化 golden JSON：`compensation_samples_golden.json`（补偿会话样本），由 `test_persistence_golden.py` 以相同输入重放，锁字节级序列化（放置校正样本 golden 随 issue #594 机制退役一并删除）
- `step_testkit.py` — step 级共享替身与装配单点：窄构造工厂（`make_follower`/`make_searcher`/`make_executor`/`make_prior_builder`/`make_station_provider`）、记录型替身（`RecordingRobot`/`LogRecorder`）、`MockAI` + `drive_orchestrator`（orchestrator 级 AI fake 与事件链驱动）、补偿会话 `FakeCompensation*` 四件套、放置会话 `FakePlacement*` 四件套、`FakeRobotService`、`StepEnv`/`VmHeightSeam`；本目录各测试 + calibration/ 会话测试跨目录复用
- `test_agent_flow.py` — orchestrator + 任务对象 + 服务对象全 mock 流程测试：取消/异常/停止/复位快速失败路径与 mock 栈专属边界（托盘占用/块缺失/六块全流程/报告三态落盘）；真 AgentContext 工厂 `make_ctx` 被 `test_agent_wiring.py` 复用
- `test_orchestrator_error_latch.py` — ERROR 停留与闩接线（工包 F，#1815）：HaltRequired/持块态异常与 False→ERROR+闩（无自动复位不标记完成）、force 不可绕闩、断线复位保持 ERROR 重连不自动继续、显式复位成功才清闩回 IDLE、重复 stop 不清闩、持块停止转 ERROR、无持块异常维持旧自动复位回归、语音复位解闩（评审修复 SP2）
- `test_agent_wiring.py` — 装配接线锁（issue #429）：任务工厂构造期显式窄依赖装配、共享同一 CancellationGuard（刻意读写私有字段的接线锁，纪律 2 豁免在案）
- `test_assembly_position_prior.py` — 槽位建档与站位过滤（issue #341/ADR 0014）：主观察位一帧六槽同帧全检建档、`eligible_stations` 未示教跳过/重复去重
- `test_assembly_recovery.py` — 恢复协调 L1（工包 F，#1815）：原位 empty+carry→归还→复检 returned、original_present→not_picked 无释放无归位、blocked/unknown 子点耗尽 halted 保留吸盘、归还运动失败/复检失败 halted、硬故障不动、pick 在途 halted、stop 打断原样上抛；深查三态（仍持有转归还/落点有证据 released_at_target/无证据 halted）；替身真实区分指令回执与视觉 carry 证据（return True ≠ 归还成功）；硬故障 cause 路由不派恢复运动、blocked 子点复核、is_hard_fault 纯函数；runner 级闭环（execute_one→恢复→独立步继续，评审修复 SP1/SP4/SP5）
- `test_assembly_step_order.py` — 拍摄路径换序（issue #188）：单步「先托盘后物块」、已在观察位跳过 goto、失败播报顺序 TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND
- `test_assembly_sequence.py` — 显式动作序列 L2（工包 E，#1814）：N+0 入槽/N+1 叠放成功与关系提交、红块黄槽承载解析（SUPPORT_BLOCK 现拍 + 入槽记录 hint）、N+2 第三步承载占用 blocked、持块中承载失守 phase=carried 结构化异常、复检失败 attempted 占用保留、重复源/承载未验证/占用拒绝；fake 只注入世界观测与失败旋钮，选择/组装/足迹投影复用生产纯函数
- `test_board_follow.py` — 板位姿观测编排（issue #273/ADR 0011；局中跟随 2026-09-27 退役）：开局锚点对齐、复检失败不毒化、等高几何板锚点（SUPPORT_BLOCK 表面解算 + 层判别）、槽候选已放块排除（#1943）
- `test_board_pose.py` — 托盘整板位姿估计：观测 constellation + 锚点 → 刚体变换 M；特征不足/几何矛盾诚实返回 None（L0）
- `test_centered_measurement.py` — 测量归中双拍服务对象（issue #673 期 5）：找块/找槽/落槽复检/放置确认各入口双拍全流程、开关两侧行为锁、粗拍失败透传与精拍丢目标显式报错
- `test_config_committer.py` — 配置事务管家（issue #309）：验证 → diff → 热应用 → 全成才提交的事务顺序，需重启字段显式分类不伪装生效
- `test_config_hot_update.py` — 配置热更新：Web 保存后 AI/VM/Robot/Speech 客户端 apply_config 内存同步、外部操作守卫
- `test_core_modules.py` — 核心模块集成（全 mock）：Config 加载、目标位姿合成、意图模糊匹配、AgentState、地址解析（姿态数学/协议契约在 tests/robot_protocol/ 单点锁，AI 解析在 ai/ 域）
- `test_debug_vm_cli.py` — `embodied-agent debug vm` CLI helper（issue #21）：任务卡场景映射表 `_CAPTURE_SCENE_MAP` 与 move 动作中文化转换 `_convert_moves`
- `test_mapping_single_station.py` — 单站位槽侧建档 OpenCV 后端测试（issue #341）：一图多色只调一次、tray_floor 作用域、缺本地颜色档案单独跳过不阻断
- `test_motion_architecture.py` — 运动调用架构锁：AST 扫描 src 生产代码，运动只许经跨运动边界动作原语
- `test_motion_configuration.py` — MotionConfigurationRepository：动作目录覆盖全部业务流、覆写需确认、修订冲突保留最新、快照不可变、非法文档拒绝
- `test_motion_flows.py` — 运动业务流（L1）：按业务组选 profile、手动操作下一请求读最新配置、启动读配置不阻塞事件循环
- `test_motion_hub.py` — MotionControlHub 状态机（issue #667）：激活互斥/幂等/释放权属/require 入口闸 + debug 心跳租约与会话 liveness 僵持自动释放；注入 `now` 控时不真等；闩锁（工包 F #1815）：force 不可绕、deactivate 无效、判死不释放、unlatch 解除
- `test_observation_stations.py` — 子观察点自动命名公式锁（issue #618）：`sub_station_name`/`sub_station_note` 输出逐字锁定，改名实验时红为合法红
- `test_optical_centering.py` — 光心归中原语（issue #670）：`centered_capture_pose` 有/无模型两分支、`reobserve_centered` 两拍流程与零/多目标显式报错（L0 + 服务对象）
- `test_persistence_golden.py` — 持久化 golden 字节级锁定（issue #399）：放置校正样本与补偿 samples.json 重放后读逐字段相等、重写输出字节相等
- `test_placement_composition.py` — 放置校正栈纯合成（issue #285）：`compose_place_pose` 各补偿分量施加顺序（yaw→推压→高度）与符号约定（L0）
- `test_robot_client.py` — RobotClient 客户端语义（真实 TCP 环路连 simulator robot_server）：锁内惰性重连、探活复用业务连接、send_command shield/取消、release 双发兜底、速度挡位与运动档案解析
- `test_robot_service.py` — RobotService 命令编排与位姿合成（mock client）：抓/放序列、速度挡位、软限位、吸附静止、垂直度与补偿叠加、最近对齐抓取
- `test_robot_tcp_server_script.py` — AUBO lua 脚本 `robot_tcp_server.aubo` 源码级契约：到位确认后 OK、吸附稳定延时、五档运动档案参数化、可选 gear 字段
- `test_runtime_config.py` — `runtime_config_items` 缺省补全与校验：缺字段恢复默认值、非法 manifest/相机模型/颜色档案/证据哈希拒绝、配置层无域 import 锁
- `test_same_color_placement_confirmation_repro.py` — 同色块压同色托盘放置确认回归：不宣称视觉确认成功、异色可见托盘失败保护、place 命令失败保留 attempted 占用（工包 E #1814：释放尝试即占用、失败不当空位重放）
- `test_speech_parallel.py` — 播报与运动并行 + Announcer 串行（issue #340）：运动不等播报、单槽 FIFO 零重叠、停止 cancel 清队并掐断在途播报
- `test_task_activity.py` — TaskActivity 结构化事件契约（issue #393）：announcement_text 与历史播报文案逐字一致、payload 为 GUI 投影消费契约
- `test_vision_service.py` — VisionService 消歧隔离（经 VmDetectAdapter）：多候选取最近建图位、全部排除返回 None、无提示取首个、confirm_placed 依赖 find_tray、reset_game 清空
- `test_visual_search.py` — 反应式视觉搜索（issue #341）：块侧遍历/重拍/首命即停/预算耗尽、槽侧观测池合并与早停、执行器恢复集成、未接线旧行为不变
- `test_waypoint.py` — 航点状态与置顶持久化：遗留航点默认未置顶、示教后置顶存活重启、内置航点保护
- `test_workspace.py` — 任务二工作区 aggregate（issue #311）：本局唯一放置表（工包 E）——PlacementRecord 两级确认、放置表派生排除、承载资格与占用拒绝
- `testkit_data.py` — agent 测试数据单一事实源：点位名/位姿（`SOURCE_POSE`/`TARGET_POSE`/`AWAY_POSE`）与 fake 子点位（`SOURCE_SUBS`/`TARGET_SUBS`）只在此定义一次；生产名字从 `AREA_MAIN_STATIONS` 与 `robot_protocol.waypoint_names` 派生不重写

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
