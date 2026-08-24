# motion/ — 运动模块

一句话定位：运动动作目录与配置快照（configuration）+ 配置快照到流程语义对象的组合（executor）+ 各业务流程的运动语义实现（flows/）。任务对象不读动作 ID，只调用 flow 的业务语义方法。

## 文件地图

- `configuration.py` — 36 项运动动作目录、档案分配不可变快照、超档确认与原子持久化；由 `MotionManager` 与六类 flow 接入全部生产运动边界；`MOTION_ASSIGNMENTS_CONFIG_ITEM` 现场配置项描述符（#813：assignments.json 创建/校验归属本模块，组合根 `cli.runtime_config_items()` 装配）
- `executor.py` — 运动配置快照到流程语义对象的组合入口
- `flows/base.py` — flow 基类（业务语义方法与运动语义、点位缺失恢复的统一骨架）
- `flows/task1.py` / `flows/task2.py` — 任务一/任务二的流程绑定运动语义对象（`Task1Motion`/`Task2Motion`，任务启动时创建一次，冻结本轮配置快照）；`Task2Motion.move_to_centered_observation(pose, area)` 是归中双拍的中段微移（#673）：档位沿用所在区观察位动作（源区=前往物块观察位、目标区=复测观察位），不新增动作目录项（assignments.json 键集全等校验，加项破坏存量现场配置）
- `flows/placement.py` — 放置校正/补偿会话的运动语义
- `optical_centering.py` — 光心归中能力件（issue #670 期 2 落地，#673 期 5 接任务流）：纯函数 `centered_capture_pose`（有模型用 `GlobalCameraModel.optical_footprint_xy` 光轴落点、无模型走机械偏移 fallback，只改 xy 一步到位）+ 服务对象 `OpticalCentering.reobserve_centered`（粗拍定位 → 移位对光心 → 精拍复测，detect/move/model_provider 全注入，零/多目标与无模型显式报错不兜底；`OpticalCenteringError.stage` 区分粗拍/精拍失败阶段）+ 任务测量双拍适配层 `CenteredMeasurement`（期 5，#673）：三处测量调用点（源区找块/目标区找槽/落槽复检，方法形态镜像 VisionService 多一个 motion）统一接入 reobserve_centered——detect = 既有选择管线原样跑一遍返回选中候选像素 dict，选择/消歧/排除零复制；配置开关 `task_optical_centering_enabled`（热读，默认开）：开=双拍精度优先，关=竞速单拍；VM 后端/模型未发布/平面未存档 = 前提缺失自动单拍并留 `task_optical_centering` 日志（能力边界声明，非失败兜底）；粗拍选择失败原样透传现有失败路径，精拍丢目标显式报错绝不静默回退粗拍；日志证据链「粗拍位置 → 归中移位量 → 精拍位置」；消费方 = 任务二装配步（agent/registry 工厂接线）与补偿会话 `_place_one`（cli 接线），均经构造注入、None = 未接线旧行为边界
- `flows/homography.py` — 标定扫点的运动语义（`return_to_base` 回扫点基准位姿：归中后基准 = 归中观察位而非示教观察位（#670 期 2 起；#734 起由 locate 归中定位步写入），沿用回基准动作档案）
- `flows/manual.py` — 手动/点动路径的运动语义；模块级纯函数 `jog_step_deltas`（axis/direction/步长 → 平移增量米或旋转增量弧度）是单步点动映射的唯一实现，统一端点 `/api/motion/jog` 与旧 `/api/debug/arm/jog`（4c 删除）共用（issue #667 期 4a）
- `flows/recovery.py` — 停止、复位与异常恢复的运动语义

## 关键约定

- **任务对象边界**：任务对象不读取动作 ID、档案分配或配置 `revision`，只调用具体 flow 的业务语义方法；停止/复位/异常恢复一律经 `recovery()`（详见 [`../agent/AGENTS.md`](../agent/AGENTS.md) 运动配置快照与严格边界）。
- **场合→动作的分工（#372 评审结论，防重复提议）**：「场合→动作」的选择（正式步/复检/建档/搜索各走对应 action）归属 agent 层，是有意分工；motion 层只管动作语义与档案，不建议下沉。
- **动作目录变更（新增动作三步，issue #817 确认）**：新增动作只动 `configuration.py` 单点——① `MotionActionId` 枚举加一个成员（值为稳定配置键，历史命名不可改）；② `ACTION_CATALOG` 加一行 `_action(...)`（flow/标签/默认档案/推荐上限/风险级）；③ assignments.json 键集全等校验兜底（`_validate` 对 catalog 与分配做 missing/unknown 全等校验，加项会破坏存量现场配置——属预期，需现场重发布分配）。flow 与页面经快照消费；超档（超过默认挡位）需要确认流程，不得绕过。
- **运动日志**：motion/flows 的执行日志按 issue #224 最小运动日志规格输出结构化 JSON（流程、业务操作、动作 ID、实际档案、配置 revision、超限状态），复用 `AgentLogger.log`，不套用 `@logged` 装饰器（见 [`../AGENTS.md`](../AGENTS.md) 中 `logging_utils.py` 说明）。

## 插拔验收（issue #817）

- **§8 五锚点（2026-08-24 通过）**：①契约+登记——flow 经 MotionManager 工厂按场合显式创建并冻结配置快照，消费方（agent 任务经 ctx、calibration 会话、gui/api/motion*、debug）全部构造注入，无消费方自选实现；flow 无多实现需求，§2.1 不强制 Protocol；②多步流程——flow 是「场合→运动语义」对象而非步骤序列（§3.3 不命中），任务级步骤编排在 agent 层（#372 评审结论的有意分工，不下沉）；③反向依赖——只向下（robot_protocol / runtime_config / camera / 包内），零上层 import；④测试接口断言——test_motion_* 四件无生产对象私有断言；⑤算法开关——`task_optical_centering_enabled` 已开关化且热读、不进指纹（#673 评论裁决），无其他命中 §5 的算法。
- **MotionManager 工厂形态（裁决：保持 start_\* 现状，不改显式注册表，防重复提议）**：flow 既非多实现插件（§2.1 不命中）也非流程动作（§3.3 不命中），消费方按业务场合显式调 `start_task2()` 等反而静态可读；改注册表是把简单工厂过度工程化（规范 §4 反对过度工程）。先例：#372 评审结论条目。
