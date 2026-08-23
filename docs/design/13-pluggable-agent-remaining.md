# 插拔式改造 Agent 侧剩余盘点与路线图（2026-08-23）

> 定位：对 `src/embodied_agent/` 插拔式改造完成度的**全量盘点报告**与剩余工作索引。
> 判据：[`11-pluggable-module-spec.md`](11-pluggable-module-spec.md) 第 8 节五锚点；
> 状态源：常开票 #680；收口索引票：#819（各方向子票挂于其下）。
> 方法：主会话逐模块**逐行通读**生产代码（非子代理粗扫），逐锚点核查；本文只落结论与证据，
> 可执行技术路线在各子票 body。覆盖：顶层骨架全部（cli/config/health/runtime_config/atomic_io 依赖面）、
> robot 全部 6 文件、motion 全部（configuration/executor/flows 6 件/optical_centering）、camera 全部
> （model/store）、net/tcp_line_client 基类、gui/server.py、debug/router.py；已交付域
> （calibration/speech/agent/vision 内部）采信 #680/#685 逐 PR 交付记录未复读。

## 1. 总表：agent 侧模块 × 完成度

| 模块 | 状态 | 证据 / 归属 |
| ------ | ------ | ------ |
| calibration（标定四会话 + 补偿 + 放置） | ✅ 已交付 | #670/#734（期 1/2）、#672（期 3 序列引擎）、#781（补偿 PR #787）、#791（放置 PR #792）；债务 #783 |
| motion_hub（运动控制统一，期 4） | ✅ 已交付 | #667（PR #706/#707/#708） |
| 任务 2 归中精拍（期 5） | ✅ 已交付 | #673（PR #710） |
| net | ✅ 已交付 | #774（PR #779）；债务 #776 |
| gui | ✅ 已交付 | #788（PR #793）；债务 #789 |
| speech | ✅ 已交付（波 2 PR #801 待合） | #790（PR #799/#797）；债务 #800 |
| agent + ai | ✅ 已交付 | #803（PR #809） |
| vision | 🔶 待合 | #804（PR #807 评审通过待合并） |
| deploy | 🔶 待合 | #805（PR #808 评审通过待合并） |
| simulator | 🔶 在途 | #811（sim 分支流程，agent 侧不关文件） |
| debug | ✅ 已交付 | #679 组合根窄注入（PR #716） |
| **robot** | ❌ 未验收 | #680 表「其余模块 未排期」→ 子票 #816 |
| **motion** | ❌ 未验收 | 同上 → 子票 #817 |
| **camera** | ❌ 未验收 + 兼容 shim 无删除时限 | 同上 → 子票 #818 |
| **顶层骨架（config/health/runtime_config 等）** | 🔶 部分清零（config/health 已解决 #815/#814；runtime_config 剩 #813） | #815/#814 已消除 2/8 处 → 剩 #813 |

## 2. 新发现：顶层骨架 → 领域层反向 import（规范 §6 硬规则违规）

规范 §6 分层中「net/顶层骨架」位于领域服务层**之下**，禁止向上 import；规范明示历史违规已全部消除且「不得再新增」。本次盘点实扫发现 3 文件 8 处存量残留（规范成文前遗留，此前未登记）：

| 文件：行 | import 对象 | 用途 |
| ------ | ------ | ------ |
| `config.py:10` | ~~`speech.endpoints.DEFAULT_SPEECH_ENDPOINTS`~~ | ~~`AppConfig.speech_url` 字段默认值~~（✅ #815 已解决：值对象下沉 `net/speech_endpoints.py`，config 向下消费） |
| `health.py:17` | ~~`speech.health_probe`（WORDING_HEALTH_MONITOR / probe_speech_health_sync）~~ | ~~语音 HTTP 探活兜底~~（✅ #814 已解决：探活描述符注册表化，两段式语义随 `make_speech_probe` 适配器归还 speech 模块） |
| `runtime_config.py:14-18` | `agent.tasks.observation_stations` | 观测站位配置 create/校验 |
| `runtime_config.py:19` | `calibration.placement.correction.PlacementCorrectionStore` | 放置校正数据校验 |
| `runtime_config.py:20` | `camera.store.CameraModelStore` | 相机模型指纹校验 |
| `runtime_config.py:21-24` | `motion.configuration` | 运动配置 create/校验 |
| `runtime_config.py:25` | `robot.waypoint.DEFAULT_WAYPOINTS` | 点位默认补建 |
| `runtime_config.py:26` | `vision.opencv.color_profile.ColorSample` | 颜色档案校验 |

其中 runtime_config 还伴随第二重问题（规范 §1）：骨架文件硬编码全部领域的存档 schema 知识（`_validate_colors` 逐样本校验、`_validate_placement` 证据哈希链……），新增现场配置项必须改骨架文件——这是「调度核心硬编码能力知识」的典型形态，解法即规范 §4 的显式注册表 + 组合根装配。

反面对照（实扫确认干净）：`net/` 零领域 import；agent/calibration/robot/motion/camera/vision/speech 零 gui import；vision 零 calibration import；robot 零上层 import。

### 修复方向（子票，文件面零重叠可并行）

1. **#815 SpeechEndpoints 下沉 net/**（✅ 已解决）：值对象零 I/O，随依赖方向下沉骨架层；speech 与 config 均向下消费；不留 re-export（ADR 0017 前例）。
2. **#814 health 探活描述符注册表化**（✅ 已解决）：speech 两段式探活（WS 捷径 + HTTP 兜底）整体归还 speech 模块的适配器工厂，monitor 改收 `probes: Mapping[ServiceId, ProbeDescriptor]`——顺带把「加服务改 N 处」收敛为「登记一行」。
3. **#813 runtime_config 配置项注册表化**：定义 `RuntimeConfigItem` 契约（key/kind/create_default/validate），描述符归还各 owner 模块，cli 组合根装配条目表；行为等价是硬约束（现有测试零改动通过）。

## 3. 未验收模块评估（robot / motion / camera）

三模块从未过 §8 正式验收（#680 表「其余模块 未排期」）。本次逐文件初读预判：

### 3.1 robot（→ #816）

- **合规面**：服务对象形态（RobotService 高阶方法，§3.2 范例）；消费方全部构造注入；RobotClient 经 #774 接口化、测试私有断言清零；跨模块运动互斥走 MotionControlHub（#667 终态）；协议原语已下沉 robot_protocol（ADR 0017）。
- **新发现（全读确认）**：`RobotClient.apply_config`（client.py:214-224）直写基类私有
  `_host/_port` 并直调 `_close()`；`VmClient.apply_config` 同款（vision/vm/client.py:58-64，
  还直写 `_timeout`）——#774 把基类 host/port/timeout 做成只读属性后，两个子类的热更新
  只能绕过公开面。修复落点在 net 基类（提公开「重配置」钩子，语义 = reset_cooldown +
  disconnect 的组合），已登记 #776 债务票；#816 验收时核对修复落地。
- **待裁决**：
  - `set_placement_correction_stack_provider` 构建后整体替换（service.py:43-45, 280-284；cli.py:554-565）——破除 robot↔校正服务构造环的后注入接缝，预判保留并落档理由；
  - `pick_at`/`place_at` 写死步骤序列（service.py:188-228）——预判维持服务对象高阶方法（§3.3「不强行套序列」），落档防重复提议；
  - RobotService 职责宽度（连接/点位/抓放/位姿合成）——预判不拆（删除测试：拆了只搬复杂度）。

### 3.2 motion（→ #817）

以下均经逐行通读确认（flows 六件 + configuration + executor + optical_centering）：

- **合规面**：动作目录单点（ACTION_CATALOG，新增动作只动 configuration.py，键集全等校验兜底）；flow = 场合语义对象 + 配置快照冻结；`task_optical_centering_enabled` 已开关化（#673，不进指纹的裁决已落评论）；光心归中能力件已交付（#670/#673）。
- **待裁决**：MotionManager 六个 `start_*` 工厂方法（executor.py:30-50）是否改注册表——预判不改（flow 非多实现插件、非流程动作，§2.1/§3.3 均不命中；注册表化是过度工程），结论落 motion/AGENTS.md。

### 3.3 camera（→ #818）

以下均经逐行通读确认（model.py 纯数学零 embodied_agent import 实读核实）：

- **合规面**：#717 原生模块化；零领域 import 红线有文档声明且实扫确认；畸变三级开关 + 等效指纹链（#670 期 1）；订阅注册在组合根；测试 L0 golden 齐备。
- **缺口**：`_KEY_ABSENT` v1 兼容分支（store.py:36, 162-163, 294-306）只有「换季后可删」注释，**无删除时限登记**——违反规范 §2.3 与少兼容纪律。#818 内完成时限声明 + 删除范围预登记（连带 v1 golden 用例）。

## 4. 在途与债务（不占新票，#819 盯梢）

- **待合 PR**：#801（speech 波 2，#790 收官）、#807（vision #804）、#808（deploy #805）——评审均已通过，合入即对应域收官。
- **在途**：#811（simulator 锁语义接口化，sim 分支流程）。
- **债务票**：#776（net）、#783（calibration）、#789（gui）、#800（deploy）——保持原迁移票父子关系；#735（tip 拆独立工具标定模块，方向票）已挂为 #819 子票。
- **测试治理**：#685 存量清单 agent 侧已全部核销，终块为 #811（sim 侧 4 处）。

## 5. 路线总图

```
#815 endpoints 下沉（小） ─┐
#814 health 注册表化     ─┼─ A 组：骨架反向依赖清零（可并行）
#813 runtime_config 注册表化 ┘
#816 robot 验收 ┐
#817 motion 验收 ┼─ B 组：未验收模块 §8 锚点验收（可并行）
#818 camera 验收 ┘
#735/#776/#783/#789/#800 ── C 组：已登记债务/方向（按原票节奏）
PR #801/#807/#808、#811 ── D 组：在途盯梢
```

A、B 两组全部合入后：骨架层零领域 import、#680 状态表无「未排期」行，agent 侧插拔化即全线收口（剩 C 组债务按各自节奏消化）。
