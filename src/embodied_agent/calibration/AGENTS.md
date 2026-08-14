# calibration/ — 标定模块

一句话定位：所有标定数学与会话编排——放置校正、放置补偿经验、板位姿估计、工具尖点/吸盘垂直度、Homography 层目录与扫点、扫点网格形状。纯数学与会话服务分层：纯函数模块不碰 I/O，会话服务负责编排与持久化入口。

## 文件地图

- `placement.py` — 放置专用六自由度刚体校正数学（`RigidCorrection`/`apply_correction`/`relative_correction`/`mean_correction`）、样本模型与持久化仓库（启用样本平均、标定指纹绑定）；另承载放置高度偏移标量与迁移审计的持久化（ADR 0013）；四元数/向量旋转原语在 `robot/pose.py`（issue #385 后唯一实现地），位姿 dict 拆装走 `RobotPose.to_dict`/`from_dict`、会话恢复标记走 `atomic_io` 三件套（issue #399 后各自唯一实现地），本模块只 import 复用
- `placement_session.py` — `PlacementCorrectionService`：自动抓放→贴近托盘→键盘六轴点动→确认样本的会话编排；ADR 0013 后其 ΔT_mean 不再进入生产热路径，页面降级为调试/兜底工具
- `placement_migration.py` — ΔT_mean 折算迁移（issue #331，ADR 0013）：swing/twist 分解，roll/pitch 并入垂直度 ΔR、局部 XY 投影为工具推压 forward/left 增量、twist 共轭为世界 yaw 并入共享学习 yaw、Z 提为独立放置高度偏移标量；启动时一次性运行，指纹链保证崩溃安全（迁移中断只导致经验失效，不产生错误施加）
- `board_pose.py` — 托盘整板位姿估计纯函数（观测六槽 constellation + 锚点 → 刚体变换 M；贪心剔离群 + 多数原则 + 框角交叉验证；不可重建诚实声明 None；issue #273 / ADR 0011）；`BoardTransform` 施加器单点（issue #388）：`apply_points`/`apply_point_list`/`apply_frame_angles`/`apply_slot` 是 M 施加语义（点集变换、框角 mod-90 折叠、单槽传播 None 保持）的唯一实现地；mod-90 折叠与 4θ 圆均值复用 `robot/pose.py` 共享原语（issue #386）
- `board_observation.py` — 全板观测编排单点（issue #388）：`observe_board()` 统一「亮灯 → GETPOSE → detect_trays_multi → 已放块 detect_blocks_multi(PURPOSE_TRAY_BLOCK_TOP) → 按先验选槽（槽优先带框角、块中心顶替缺测槽 frame_angle=None）→ 灭灯 try/finally」；`BoardObservation`（pool + trays）类型住在这里；两侧业务差异（颜色集/waypoint/先验查询/placed 清单/证据 scope）全部参数注入，不 import MappingStation；槽缝键（"T_<EN>"）统一经 `WorkspaceObject.constellation_key` 单点生产（issue #390）
- `compensation.py` — 放置自动补偿数学（issue #265/#268/#328）：单层共享 yaw 递推（`SharedYawEstimator`，v6/ADR 0013）与共享工具推压经验；`PlaceHeadingFrame` 从最终法兰四元数投影工具 X 水平朝向并提供世界系 XY ↔ 放置朝向系 forward/left 唯一换系；`ToolPushCorrection` 持有工具朝向系 forward/left 补偿并按最终姿态转世界 XY；yaw 误差口径为块-框相对角 `frame_yaw_error_deg`，`transport_rotation_deg` 仅作诊断；`grip_angle_regression` 仍是诊断通道；`wrap_yaw_deviation_deg` 已迁入 `robot/pose.py`（issue #386 后全库唯一实现地），本模块只 import 复用。
- `compensation_experience.py` — `CompensationExperience`：补偿经验状态管家（issue #308），已发布快照与事务提交的唯一拥有者；六个具名窗口（`record_observation` / `set_activation` / `apply_board_follow` / `record_anchor` / `reset` / `reload`）共享 prepare → persist → publish 流程与同一把提交锁，持久化失败时旧快照继续生效，杜绝学习写盘与页面启停交错的 lost-update
- `compensation_store.py` — `PlacementCompensationStore` + `ExperienceState`：统一承载单层共享 yaw、共享 `ToolPushEstimator`、板位姿锚点和三种指纹语义；schema v6，v1-v3 旧反馈自动备份清空，v4 旧 XY 禁止猜测迁移但保留板位姿事实，v5 双层 yaw 经 4θ 圆均值合并迁移为单层共享初始值（ADR 0013），工具推压与板跟随状态分离（issue #328）
- `compensation_session.py` — `PlacementCompensationService`：六块双模式会话（学习=每块复检经 `CompensationExperience` 管家入账更新单层共享学习 yaw、板安全 yaw 与工具推压经验，入账朝向取放置后实测法兰位姿（命令≠执行的跟踪差不进经验，样本全角度落盘：抓取 RZ/放置命令 RZ/放置实测 RZ/槽角，ADR 0013）；验证=冻结经验出报告），随机错排映射，轮间人工摆回；开局一次全板观测建档六槽锚点与守卫基准，板跟随首轮首块起可用；`correction_snapshot(tray_key)` 是唯一生产读取器，一次返回单层共享学习 yaw、板安全 yaw 与共享工具朝向系 XY；旧 `compensation_provider` 已删除，禁止调用方误解 XY 参考系；补偿经验状态由管家持有，本服务只读消费 `current` 快照并经具名窗口提交变更（issue #308/#328）；会话内板动经 `_try_session_board_follow` 自动几何裁决续学（位置/歧义/框角三触发，锚点 <3 或不可重建才失败，ADR 0013）；样本落盘/锚点/补偿路由的 tray_key（"T_<EN>"）由 `WorkspaceObject.constellation_key` 单点生产，落盘字符串逐位不变（issue #390）；会话样本为冻结值对象 `CompensationSample`（+ `CommandedTarget`/`ExecutedPlacement`/`ActualMeasurement`/`PlacementDeviation`/`YawChain`/`ToolPushIncrement` 子结构），`to_dict`/`from_dict` 是 samples.json 落盘/解析唯一拆装点，可选字段 None 时键不写入（键出现语义即格式，issue #399）。
- `tool_tip.py` — 工具尖点标定：多姿态压同一固定尖点，GETPOSE 最小二乘解法兰系杯尖向量 t̄（`solve_tool_tip` / `tip_offset_world` / `ToolTipResult` / `ToolTipSolveError`；≥3 压点、姿态多样性奇异值校验、残差 RMS≤3mm，issue #291）；`tip_offset_world` 同时用于抓取位姿合成
- `verticality.py` — 吸盘垂直度标定：带载倾斜的法兰系常量校正（ΔR = R_nom(rz_确认)⁻¹·R_jog，完整旋转不剥离扭转）+ VerticalityStore 持久化（`correction.json` + `tool_tip.json`，issue #291）；`fingerprint()` 内容并入工具尖点 t̄，失效链同 ΔR（issue #268 / #254 / #291）
- `verticality_session.py` — `VerticalityCalibrationService`：工具刚体标定会话（ΔR 阶段后新增可选尖点 t̄ 阶段：`start_tip_calibration` / `tip_jog` / `tip_press` / `tip_confirm`；零自动运动，x/y/z 平移步长 0.5/1/2/5/10mm + roll/pitch/yaw 旋转，45° 会话硬边界；`cancel` 覆盖新阶段，issue #268 / #254 / #291）
- `grid_shapes.py` — GridShape 扫点网格形状对象体系（注册表按名解析；grid3x3/ring8/cross5/grid4x4，N 点扩展只动这里）
- `homography_catalog.py` — HomographyCatalog 标定层目录（作用域/持久化/迁移/热更新生命周期；默认层发布/降级/删除由单一 reconcile 维护；「写入即通知」为内置订阅机制（issue #401）：`add_subscriber`/`remove_subscriber` 多订阅者列表，写入路径持久化完成后逐个广播、单订阅者异常不阻断其余（speech client 先例），构造参数 `on_change` 保留为注册首订阅者的便捷写法；进程内唯一生产实例在 cli 组合根创建，订阅（vision 热更新/placement_correction 刷新/placement_compensation 刷新）全部在组合根注册）
- `homography_sweep.py` — HomographySweepService 标定扫点会话服务（会话 dataclass + 网格/合成/检测/求解编排；`catalog` 必填注入——生产始终为组合根唯一实例，兜底自建已删除（issue #401）；`__init__` 注入 `tool_tip_reader`，anchor 阶段有 t̄ 时把法兰 XY 补偿为杯尖（物块中心）XY，无 t̄ 维持旧口径；issue #127 / #291）

## 关键约定

- **修正链概念总览**：六层修正机制（Homography/垂直度/尖点/放置校正/补偿经验/板位姿）的分工、施加顺序与失效链见 `docs/calibration/correction-chain.md`；本文件只讲代码文件地图。
- **补偿经验唯一入口**：补偿经验状态的读写一律经 `CompensationExperience` 具名窗口，任何会话/页面不得绕过管家直接拆 `ExperienceState` 字段（issue #308）。
- **板位姿裁决归属**：本模块提供整板位姿估计纯函数（board_pose.py）、M 施加器与全板观测编排（board_observation.py）单点；任务二的触发/裁决/提交顺序归 `agent/workspace.py` 的 `AssemblyWorkspace` 与 `agent/tasks/board_follow.py`（issue #311 / ADR 0011）；锚点更新语义（观测优先、缺测传播决策、累计真实转角不折叠）归 `compensation_store.py` 的 `ExperienceState.with_board_follow`。
- **视觉消费口径**：复检/落槽测量统一走 `VisionService.measure_placement`（双帧复核 + 最近点 + 槽位容差），会话不自行解算（issue #310）。
- **持久化位置**：样本、经验、校正文件统一落 `runtime_config/calibration/`。
- **持久化拆装单点（issue #399）**：位姿 dict 序列化/解析唯一走 `robot/pose.py` 的 `RobotPose.to_dict`/`from_dict`（float() 包装是格式的一部分，homography 层内容指纹对其取 SHA-256）；会话恢复标记三件套唯一走 `atomic_io`（版本不匹配语义参数化：放置校正/垂直度抛 ValueError、补偿作废删文件）；字节级兼容由 golden 测试锁定（tests/vision/test_homography_catalog.py::TestGoldenByteContract、tests/agent/test_persistence_golden.py）。`status_view` 生效校正读 `refresh_current_correction` 维护的内存快照，不再绕过缓存现算（语义变化已确认）。
