# 2026-08-24 robot / motion / camera 三模块插拔规范 §8 五锚点正式验收（#816 / #817 / #818）

## 背景

`robot/`、`motion/`、`camera/` 是常开票 #680 状态表「其余模块 未排期」的存量模块，
从未过规范 §8 五锚点正式验收。2026-08-23 盘点初读预判三模块大体合规；本组三张子票做
正式验收 + 裁决落档 + minor 顺手修（#818 有注释改动）。三票结论均逐锚点实扫后落
对应 issue 评论，`#680` 状态表回写三行。

## 修改文件

#818（camera，注释 + 文档）：
- `src/embodied_agent/camera/store.py` — `_KEY_ABSENT` v1 兼容分支三处（哨兵 /
  `load()` / `_content_sha256`）注释补删除时限（现场相机模型文件全部经新版重发布后，
  预计 2026 年秋季赛前复标后）+ 本票号（#818）+ 连带删除测试预登记
  （`test_legacy_file_without_eccentricity_key_loads`）
- `src/embodied_agent/camera/AGENTS.md` — 新增「验收与兼容」节：§8 五锚点结论 +
  v1 兼容分支删除时限与删除范围登记

#817（motion，仅文档）：
- `src/embodied_agent/motion/AGENTS.md` — 「动作目录变更」补「新增动作三步」接入面
  （MotionActionId 枚举 + ACTION_CATALOG 一行 + assignments.json 键集全等校验兜底）；
  新增「插拔验收」节：五锚点结论 + MotionManager 工厂形态裁决（保持 start_\* 现状）

#816（robot，仅文档）：
- `src/embodied_agent/robot/AGENTS.md` — 新增「插拔验收」节：五锚点结论 +
  三裁决记录（抓放序列保持服务对象方法 / provider 后注入接缝保留 / RobotService
  职责不拆）+ #776 apply_config minor 归属核对（不修）

## 新增/变更的功能点

### 三票五锚点实扫结论（全部通过，详见各 issue 评论）

- **#816 robot**：①契约+登记——消费方（agent ctx、calibration 三会话、debug/arm_routes、
  gui/api）全部构造注入，组合根唯一实例化于 cli.py；RobotService 无真实多实现需求，
  §2.1 不强制 Protocol；②多步流程——`pick_at`/`place_at` 保持服务对象高阶方法
  （裁决点①）；③反向依赖——只向下（config/logging_utils/net/runtime_config/robot_protocol/
  包内），calibration→robot `motion_hub` 3 处为 §6 明示目标形态；④测试接口断言——
  test_robot_service/client/waypoint 无私有断言；⑤算法开关——无命中 §5 判据算法。
- **#817 motion**：①契约+登记——flow 经 MotionManager 工厂显式创建并冻结快照，消费方
  全注入；②多步流程——flow 为「场合→运动语义」对象非步骤序列（§3.3 不命中），任务级
  编排在 agent 层（#372 评审结论）；③反向依赖——只向下；④测试接口断言——test_motion_*
  无私有断言；⑤算法开关——`task_optical_centering_enabled` 已开关化热读不进指纹（#673 裁决）。
- **#818 camera**：①契约+登记——消费方向下 import 值对象与 store，订阅集中组合根
  `register_camera_model_subscribers`；②多步流程——本模块无（标定会话编排归 calibration）；
  ③反向依赖——只向下（robot_protocol/atomic_io/numpy/cv2），零领域层 import；④测试接口
  断言——camera 两件无私有断言；⑤算法开关——畸变三级语义 + 等效指纹链（#670 期 1）已交付。

### 裁决记录

- **#816 裁决点①**：抓放 = 原子业务操作（§3.3「单步就能完成的操作直接调服务对象，
  不强行套序列」）；settle 时序与撞机防护注释高度局地，抽动作序列只搬复杂度——保持。
- **#816 裁决点②**：`set_placement_correction_stack_provider` 后注入接缝保留——为破除
  「robot↔放置校正服务」构造环；provider 是事件循环内同步调用，不能现读盘（阻塞 I/O），
  组合根维护内存快照后整体注入（cli.py:568-590）。
- **#816 裁决点③**：RobotService 四类职责不拆（深模块）。
- **#816 #776 归属**：`RobotClient.apply_config` 直写基类私有 `_host/_port` + `_close()`
  （VmClient 同款）——修复落点 net 基类「重配置」钩子，#776 仍 open，本票仅核对归属不修。
- **#817 裁决点①**：MotionManager 六个 `start_*` 工厂**不改显式注册表**——flow 非多实现
  插件（§2.1 不命中）非流程动作（§3.3 不命中），显式调用静态可读；改注册表是过度工程
  （§4 反对）。防重复提议（先例：#372）。
- **#817 裁决点②**：新增动作接入面 = 单点（configuration.py）「新增动作三步」。

### #818 少兼容删除时限登记（规范 §2.3）

`_KEY_ABSENT` v1 兼容分支（`store.py` 哨兵 + `load()` + `_content_sha256`）删除条件：
现场相机模型文件全部经新版重发布（含 `cup_eccentricity_xy` 键）；预计时限 2026 年
秋季赛前复标后。到期连同 `tests/embodied_agent/camera/test_camera_model_store.py` 的
v1 字节级 golden 用例 `test_legacy_file_without_eccentricity_key_loads` 一起删，
删后派子代理全仓扫描相似残留。

## 测试结果

- 局部（camera 全目录 + robot service/client/waypoint + motion 四件）：
  `uv run pytest tests/embodied_agent/camera/ tests/embodied_agent/agent/test_robot_service.py
  tests/embodied_agent/agent/test_robot_client.py tests/embodied_agent/agent/test_waypoint.py
  tests/embodied_agent/agent/test_motion_architecture.py
  tests/embodied_agent/agent/test_motion_configuration.py
  tests/embodied_agent/agent/test_motion_flows.py tests/embodied_agent/agent/test_motion_hub.py -v`：
  160 passed
- 全量：`uv run pytest tests/`（结果以最终交付为准，见下）
- `uv run ruff check src/ tests/` 通过；本票无 .py 逻辑改动（store.py 仅注释），
  未跑 `ruff format`（无格式化需求）

## 遗留问题或下一步计划

- `RobotClient.apply_config` / `VmClient.apply_config` 直写基类私有字段的修复落点
  net 基类「重配置」钩子，随 #776 收口（本票不修）。
- 三票均未发现 major 问题、无需另开子票；`#680` 状态表 robot/motion/camera 三行回写
  「已验收」+ 本票号。
