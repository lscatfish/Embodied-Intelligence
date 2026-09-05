# motion/ — 运动模块

一句话定位：运动动作目录与配置快照（configuration）+ 快照到流程语义对象的组合（executor）+ 各业务流程的运动语义实现（flows/）+ 光心归中能力件（optical_centering）。任务对象不读动作 ID，只调用 flow 的业务语义方法。

## 文件地图

- `configuration.py` — 36 项运动动作目录（`MotionActionId` 枚举 + `ACTION_CATALOG`，字段：flow/标签/默认档案/推荐上限/风险级）、档案分配不可变快照 `MotionConfigurationSnapshot`（revision/assignments/超档确认）、超档确认与原子持久化 `MotionConfigurationRepository`（**落盘一律走 `atomic_io.write_json_verified`，issue #1032，断电位不留半截文件**）；`MOTION_ASSIGNMENTS_CONFIG_ITEM` 现场配置项描述符（assignments.json 创建/校验归属本模块，组合根 `cli.runtime_config_items()` 装配，issue #813）
- `executor.py` — `MotionManager`：按场合工厂方法 `start_task1`/`start_task2`/`start_homography`/`start_placement`/`manual`/`recovery`/`recovery_for` 创建绑定不可变配置快照的 flow；`load_configuration`/`save_configuration` 供配置界面读写（revision 冲突与超档确认由仓库校验）
- `flows/base.py` — `MotionFlowBase` flow 基类：结构化执行日志 `_log`、抓放复合档案 `_pick_place_speeds`、点位缺失回退 `_goto_waypoint`（missing_fallback 回原点）的统一骨架
- `flows/task1.py` / `flows/task2.py` — `Task1Motion`/`Task2Motion` 任务一/任务二运动语义（任务启动时经工厂创建一次，冻结本轮配置快照）；`Task2Motion.move_to_centered_observation(pose, *, area)` 是归中双拍的中段微移（issue #673）：档位沿用所在区观察位动作（源区=前往物块观察位、目标区=复测观察位），不新增动作目录项（assignments.json 键集全等校验，加项破坏存量现场配置）；`Task2Motion.move_to_target_carry_observation(waypoint=None)` 是目标侧持块观察位移动（#1398 携带观察独立位，不默认复用空载 target_area_obs）：档位复用 `TASK2_TARGET_REOBSERVATION`（目标区复测观察位动作，同一姿态族），不新增动作目录项；waypoint=None 取主位 `TARGET_CARRY_OBS`，缺航点沿用 go_home fallback，未示教/不可达返回 False（调用方按失败次数换候选持块观察点），不回退空载观察位；`Task2Motion.return_to_pick_origin(origin, target)` 是携带失败恢复运动语义（#1399）：回源区观察位 → 移动到 target XY/yaw/Z → place 语义释放，只做运动语义（不重算高度、不读工作区，恢复目标由 step 恢复链经 `VisionService.build_recovery_target` 组装后传入）；档位复用 `TASK2_SOURCE_OBSERVATION`（回源区观察位，与 move_to_source_observation 同档）+ 放置三档 `TASK2_PLACE_APPROACH/DESCEND/ASCEND`（与 place_block 同档），不新增动作目录项（assignments.json 键集全等校验）
- `flows/placement.py` — `PlacementMotion`：放置校正/补偿会话的运动语义
- `flows/homography.py` — `HomographyMotion`：标定扫点运动语义；`return_to_base` 回扫点基准位姿 = 归中观察位而非示教观察位（由 calibration/homography/locate.py 归中定位步写入，issue #734），动作档案沿用回观察位
- `flows/manual.py` — `ManualMotion` 手动/点动运动语义；模块级纯函数 `jog_step_deltas`（axis/direction/步长 → 平移增量米或旋转增量弧度，非法输入抛 ValueError）是单步点动映射的唯一实现，消费端点 `POST /api/motion/jog`
- `flows/recovery.py` — `RecoveryMotion`：停止、复位与异常恢复的运动语义
- `optical_centering.py` — 光心归中能力件（issue #670/#673/#1332）：
  - 纯函数 `centered_capture_pose`（有模型光轴落点/无模型机械偏移 fallback）与 `centered_capture_pose_from_observation`（issue #1332 多目 framing 原语：像素观测 → 参考锚平面近似归中位姿，只做 framing 不输出高度）
  - 纯函数 `centered_capture_pose`：有模型用 `GlobalCameraModel.optical_footprint_xy` 光轴落点，无模型走机械安装偏移 fallback，只改 xy 一步到位
  - 服务对象 `OpticalCentering.reobserve_centered`：粗拍定位 → 移位对光心 → 精拍复测；move/model_provider 构造注入、detect 调用方注入（签名 `async (waypoint) -> list[ColorCandidate]`，#1333 强类型；`CenteringResult.detection` 即 ColorCandidate）；零/多目标与无模型显式抛 `OpticalCenteringError`（`.stage` 区分粗拍/精拍失败阶段），不兜底
  - 任务测量双拍适配层 `CenteredMeasurement`：测量入口 find_tray/measure_placement（块侧 find_block 已退役，issue #1332：块定位+高度统一走 vision/multiview 多目测量；confirm_placed 已随 #1333 W3b-B2 退役——任务二复检改走观察帧四档处置）（形态镜像 VisionService 高阶测量，多一个 motion 参数）统一接入归中双拍；开关 `task_optical_centering_enabled`（config.py，热读，默认开）：关/VM 后端/模型未发布/平面未存档 = 自动单拍并留 `task_optical_centering` 日志（能力边界声明，非失败兜底）；粗拍选择失败原样透传现有失败路径，精拍丢目标显式报错；日志证据链「粗拍位置 → 归中移位量 → 精拍位置」；消费方 = 放置补偿会话单块放置编排（cli 接线，任务二装配步接线已随 #1333 W3b-B2 退役），经构造注入、None = 未接线旧行为边界

## 关键约定

- **任务对象边界**：任务对象不读取动作 ID、档案分配或配置 `revision`，只调用具体 flow 的业务语义方法；停止/复位/异常恢复一律经 `recovery()`（详见 [`../agent/AGENTS.md`](../agent/AGENTS.md) 运动配置快照与严格边界）。
- **场合→动作的分工（issue #372 评审结论，防重复提议）**：「场合→动作」的选择（正式步/复检/建档/搜索各走对应 action）归属 agent 层；motion 层只管动作语义与档案，不下沉。
- **动作目录变更（新增动作三步，issue #817）**：只动 `configuration.py` 单点——① `MotionActionId` 加成员（值为稳定配置键，历史命名不可改）；② `ACTION_CATALOG` 加一行 `_action(...)`；③ assignments.json 键集全等校验（missing/unknown）会因加项拒绝存量现场配置——属预期，需现场重发布分配。flow 与页面均经快照消费；超推荐上限（recommended_max）挡位需确认流程，不得绕过。
- **运动日志（issue #224）**：motion/flows 执行日志输出结构化 JSON（流程、业务操作、动作 ID、实际档案、配置 revision、超限状态），复用 `AgentLogger.log`，不套用 `@logged` 装饰器（见 [`../AGENTS.md`](../AGENTS.md) 中 `logging_utils.py` 说明）。

## 插拔验收（issue #817）

- **§8 五锚点（2026-08-24 通过）**：①契约+登记——flow 经 `MotionManager` 工厂按场合显式创建并冻结配置快照，消费方（agent 任务经 ctx、calibration 会话、gui/api/motion*、debug）全部构造注入，无消费方自选实现；flow 无多实现需求，§2.1 不强制 Protocol；②多步流程——flow 是「场合→运动语义」对象而非步骤序列（§3.3 不命中），任务级步骤编排在 agent 层；③反向依赖——只向下（robot_protocol / runtime_config / camera / 包内），零上层 import；④测试接口断言——test_motion_* 四件（tests/embodied_agent/agent/ 下 architecture/configuration/flows/hub）无生产对象私有断言；⑤算法开关——`task_optical_centering_enabled` 已开关化且热读、不进指纹（issue #673 裁决），无其他命中 §5 的算法。
- **MotionManager 工厂形态（裁决：保持 start_* 现状，不改显式注册表，防重复提议）**：flow 既非多实现插件（§2.1 不命中）也非流程动作（§3.3 不命中），消费方按业务场合显式调 `start_task2()` 等静态可读；改注册表属过度工程化（规范 §4）。
