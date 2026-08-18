# src/simulator 架构评审（详细版）

> 日期：2026-08-18
> 流程：improve-codebase-architecture（探索 → 候选 → 逐条闭环验证）
> 范围：`src/simulator/` 全量（16 顶层模块 + `physics/` + `web/`）+ 中立底座 `robot_protocol` 相关
> 关联 issue：#514–#523（**每个问题一条独立 issue**，本文件是它们的母文档）

---

## 0. 结论速览

| # | 问题 | 关键位置 | 性质 | issue |
|---|------|----------|------|-------|
| 1 | 渲染几何常量错住在 renderer.py，`world.panel_view` 被迫延迟 import 形成循环依赖 | `world.py:787` / `renderer.py:48-54,29` | 真摩擦（隐藏循环依赖） | [#514](https://github.com/lscatfish/Embodied-Intelligence/issues/514) |
| 2 | 两个 TCP 服务端重复 asyncio 线路生命周期 | `robot_server.py:100-161` / `vision_server.py:85-137` | 重复实现（铁律违规） | [#515](https://github.com/lscatfish/Embodied-Intelligence/issues/515) |
| 3 | 工具头安装参数正反向映射错住在 web 层 | `web/app.py:84-233` | 配置知识错位 | [#516](https://github.com/lscatfish/Embodied-Intelligence/issues/516) |
| 4 | 中立底座缺 `slerp`/旋转矩阵原语，消费方重复实现 | `robot_protocol/pose.py` + `motion_executor.py:71-94`、`camera.py:32`、`calibration/tool_tip.py:46` | 契约级（需评审） | [#517](https://github.com/lscatfish/Embodied-Intelligence/issues/517) |
| 5 | 失效注释引用已删除的 `transform/`；`_quaternion_angle` 与底座重复 | `motion_executor.py:14,76,97-100` | 失效引用 + 重复 | [#518](https://github.com/lscatfish/Embodied-Intelligence/issues/518) |
| 6 | 顶层 16 文件平铺与 `AGENTS.md` 分组错位 + `__init__.py` 全量导出 | 包根 + `__init__.py`（138 行） | 导航摩擦（重组，非深化） | [#519](https://github.com/lscatfish/Embodied-Intelligence/issues/519) |
| 7 | SimWorld 870 行聚合根 | `world.py` | **记录"不拆"决策** | [#520](https://github.com/lscatfish/Embodied-Intelligence/issues/520) |
| 8 | `MOTION_PROFILES` 挡位名字符串与 `SpeedGear` 枚举重复 | `motion_executor.py:46-53` / `robot_protocol/speed.py:9-16` | 低 | [#521](https://github.com/lscatfish/Embodied-Intelligence/issues/521) |
| 9 | `probe_host` 计算逻辑重复 | `cli.py:60` / `runner.py:57-59` | 低 | [#522](https://github.com/lscatfish/Embodied-Intelligence/issues/522) |
| 10 | 数据模型 `entities` 反向依赖配置加载器 `mount` 取默认值 | `entities.py:16,177` / `mount.py:38` | 依赖方向倒挂 | [#523](https://github.com/lscatfish/Embodied-Intelligence/issues/523) |

---

## 1. 验证方法（闭环说明）

本评审不依赖印象判断，每条结论都经过四步闭环：

1. **读码定位**：通读 `src/simulator/` 全部 16 个顶层模块 + `physics/`（world/ticker）+ `web/`（app）共 4418 行；
2. **行号取证**：用 grep 固定到具体文件:行号（正文逐条列出）；
3. **依赖方向核对**：用 grep 确认 proposed 落点是否成环（如"常量进 entities 无环""映射进 mount 会成环"）；
4. **先例/规则比对**：对照 ADR 0019 决策 9（Plate 升格）、ADR 0017 决策 1/3、CONTEXT.md 术语、根 AGENTS.md"同一功能禁止重复实现"铁律。

---

## 2. 逐条问题详情

### #514 — 渲染几何常量错位 → 循环依赖（High）

**现象**：`SimWorld.panel_view()`（world 层序列化）需要任务卡/台面几何常量，但它们的"单一数据源"在渲染层 `renderer.py`。`renderer → world` 是正向依赖，world 反向引用会成模块循环，只能用**方法内延迟 import** 掩盖隐藏依赖。

**证据（已闭环）**：
- `renderer.py:48` `TABLE_HALF_EXTENT = 0.6`；`:52` `CARD_HALF_X = 0.06`；`:53` `CARD_HALF_Y = 0.045`；`:54` `CARD_Z = 0.001`
- `renderer.py:29` `from simulator.world import TABLE_SURFACE_Z, SimWorld` → 反向必然成环
- `world.py:787` `from simulator.renderer import CARD_HALF_X, CARD_HALF_Y, CARD_Z, TABLE_HALF_EXTENT`（方法内延迟 import，docstring 自述"模块加载循环依赖"）
- `world.py:411` `from simulator.layout import default_world`（另一处延迟 import——这是 `layout → world → layout` 的**固有构造环**，属合理保留，不在本次范围）

**依据 / 先例**：ADR 0019 决策 9 已做过同样的事——渲染层 `TRAY_BOARD_*` 常量退役，尺寸下沉为 `entities.py` 的一等实体 `Plate`（`PLATE_HALF_X/Y/THICKNESS`，`entities.py:28-30`）。本次沿用同一先例。

**修复方案**：
1. `entities.py` 增加几何常量 `CARD_HALF_X/CARD_HALF_Y/CARD_Z/TABLE_HALF_EXTENT`（与 Plate 同处，单一数据源）；
2. `renderer.py` 改为从 `entities` 读（它已 import `entities.BlockColor`，`renderer.py:27`）；
3. `world.py:787` 改为模块级静态 import `entities` 常量，删方法内延迟 import。

**依赖方向验证**：`entities` 不依赖 `world`/`renderer`（已 grep），`world → entities`、`renderer → entities` 均无环。

**验证步骤**：`uv run pytest tests_simulator/test_world_model.py tests_simulator/test_renderer.py -v`；grep 确认 `world.py` 不再 import `renderer`。

---

### #515 — 两个 TCP 服务端重复线路生命周期（Medium）

**现象**：两个 asyncio TCP adapter 的连接循环/生命周期几乎逐行相同，违反根 AGENTS.md「同一功能禁止重复实现」铁律；codebase-design 术语："一个 adapter = 假设 seam，两个 = 真 seam"。

**证据（已闭环）**：同名方法行号几乎对齐：

| 方法 | `robot_server.py` | `vision_server.py` |
|---|---|---|
| `_writers` 集合 | `:100` | `:85` |
| `port` 属性 | `:102-107` | `:88-93` |
| `start()` | `:114-122` | `:95-98` |
| `close()` | `:124-132` | `:100-108` |
| `__aenter__/__aexit__` | `:134-139` | `:110-115` |
| `_handle_client` 连接循环 | `:143-161` | `:119-137` |

差异仅在：行分隔符（LF vs CRLF）、分发是 async（robot 调 `move_to`）还是同步（vision 渲染）、回执格式。

**边界（重要）**：只抽 **I/O 骨架**，不抽协议语义——ADR 0017 决策 3 明示"协议消息层刻意不抽共享，两侧各自维护 + e2e 锁字节"。基类只承载连接循环/生命周期/writer 管理，`_handle_line(line) -> bytes` 留给各 adapter 实现。

**修复方案**：新建 `src/simulator/_tcp_line.py`，薄基类 `_TcpLineServer`；`SimRobotTcpServer`/`SimVisionTcpServer` 改继承。

**验证**：`uv run pytest tests_simulator/test_robot_server.py tests_simulator/test_vision_server.py -v` 全绿；e2e（真 RobotClient/VmClient 打 sim）不回归。

---

### #516 — 工具头安装参数映射错住在 web 层（Medium）

**现象**：`mount.py` 是 `simulator.yaml` 的唯一加载入口与 `ToolheadMount` 值对象之家，但"运行态 ToolHead+SuctionSpring → ToolheadMount"反向映射与 REST 载荷映射住在 `web/app.py`（其 docstring 自称"全仓库唯一一处"）。配置知识没道理住在路由层。

**证据（已闭环）**：
- `web/app.py:84-90` `_CAMERA_FIELD_ATTRS`；`:91-96` `_SUCTION_FIELD_ATTRS`；`:196-214` `_current_mount(world)`；`:217-233` `_mount_dict(mount)`
- `mount.py:72` `class ToolheadMount`；`:126` `load_toolhead_mount`；`:160` `save_toolhead_mount`
- 依赖方向已核：`mount.py` **不依赖** `entities`（grep 证实，只 import `spring`/`errors`）；`entities.py:16` 依赖 `mount`（`CAMERA_DX_DEFAULT`）

**修复方案（关键：按依赖方向落点）**：
1. `_mount_dict` + `_CAMERA_FIELD_ATTRS/_SUCTION_FIELD_ATTRS` → 移入 `mount.py`（mount→spring/errors，无环，安全）；
2. `_current_mount` → 下沉为 `entities.ToolHead.to_mount()` 方法（entities→mount 依赖**已存在**，放这里不成环；若放 `mount.py` 会成 `entities ↔ mount` 环）；
3. `web/app.py` 改 import 复用。

**验证**：`uv run pytest tests_simulator/test_panel_mount.py -v` 全绿（断言端点行为，移动实现不破坏契约）。

---

### #517 — 中立底座缺 slerp/旋转矩阵原语（契约级，需评审）

见第 3 节（中立模块专题）完整论证。要点：`robot_protocol.pose` 自述承载"完整四元数/RPY 数学原语"，但缺 `slerp` 与 `quaternion_to_rotation_matrix`，消费方各自手写、全仓至少 3 处同类旋转数学。

---

### #518 — 失效注释引用已删除 transform/ + _quaternion_angle 重复（Medium）

**现象**：`motion_executor.py` 注释引用 `transform/`，但该包源码已删除（只剩 `__pycache__` .pyc），是失效引用；且注释声称"robot_protocol.pose 均无现成 [数学]"不准确——底座其实已有 `normalize_quaternion` 与 `quaternion_angle_deg`。

**证据（已闭环）**：
- `transform/` 源码已删除：commit `59e0b7e`「重构: transform 包内联消灭，camera_to_robot 三行算术并入 VmDetectAdapter（#424）」；ADR 0017 第 6 行亦点名 #424 删除 `transform/`；目录只剩 `__pycache__/*.pyc`，全仓无任何 import。
- `motion_executor.py:14`、`:76` 注释仍写"transform/ 与 robot_protocol.pose 均无现成 slerp"——失效 + 不准确。
- `motion_executor.py:63-68` `normalize_quaternion`（本地）；`:97-100` `_quaternion_angle`（本地，与 `pose.py:135 quaternion_angle_deg` 同数学，仅弧度/度与符号规范差异）；`:71-94` `_slerp`（底座**确实**没有，见 #517）。

**修复方案**：
1. 改失效注释：删 `transform/` 提法，准确描述"底座有 normalize/quaternion_angle_deg，缺 slerp"；
2. `_quaternion_angle` 复用 `robot_protocol.pose.quaternion_angle_deg(...) * math.pi / 180`；
3. `normalize_quaternion`：motion_executor 版本不做 `qw>=0` 规范（slerp 需保号），与底座规范语义不同——保留但注释说明为何不复用；若 #517 落地则统一。

**验证**：`uv run pytest tests_simulator/test_motion_executor.py tests_simulator/test_robot_server.py -v`；`grep -rn "transform/" src/simulator/` 无命中。

---

### #519 — 顶层平铺 vs 分组错位 + __init__ 全量导出（导航摩擦，重组）

**现象**（直接回应"结构乱、想按文件形式整理"）：`AGENTS.md` 文件地图已给出清晰分组（世界数据模型 / 渲染 / TCP 服务 / 编排），但文件系统没兑现——包根平铺 16 个 .py，只有 `physics/`、`web/` 两个子包；想找"世界数据模型"要看文档才知道是 entities+spring+world+layout 四散在包根。

**证据（已闭环）**：
- 包根文件：`__init__.py entities.py spring.py world.py layout.py mount.py errors.py camera.py renderer.py motion_executor.py robot_server.py vision_server.py runner.py cli.py settings.py`
- `__init__.py` 138 行，再导出 50+ 符号（命名空间全量摊平）
- 测试导入面：`tests_simulator/` 12 个文件从 `simulator` 包根导入（10 个 `from simulator import ...`）——重组需同步改测试导入
- `world.py` 870 行（见 #520）

**性质**：**重组（relocation）而非深化**——接口复杂度不变，只缩短导航距离。删除测试："删掉分组只是把文件放回包根，复杂度不集中" → 非必须项，是"值得"项，churn 最大。

**建议方案（需拍板分组语义）**：按文档分组下沉子包（示例）`world/`（entities/spring/layout/errors/world）、`render/`（camera/renderer）、`net/`（robot_server/vision_server）、`config/`（mount/settings）、`motion/`（motion_executor）、`run/`（runner/cli）；`__init__.py` 瘦身为门面，保持 `simulator.SimWorld` 等旧名兼容。

**顺序建议**：在 #514/#515/#516/#518 落地、边界稳定后做。

---

### #520 — SimWorld 870 行聚合根：记录"不拆"决策

**现象**：`world.py` 870 行，全仓最大类，混坐标换算/引擎镜像/抓放/布局/快照序列化/重物化六类职责。

**决策：不拆**
- ADR 0019 定义 SimWorld 持有 PhysicsWorld、实体=引擎刚体视图的**聚合不变量**；抓放语义（grip/release/move_flange）是领域核心，拆散会破坏聚合；
- 删除测试：把坐标换算抽独立模块只是搬家；把抓放拆出去会破坏"引擎是唯一权威"——复杂度不集中反而散；
- 主要症状（panel_view 摸 renderer 常量）由 #514 常量下沉消解大半。

本 issue 为决策记录，防止后续评审重复提议拆分。

---

### #521 — 挡位名与 SpeedGear 重复（Low）

**证据（已闭环）**：`robot_protocol/speed.py:9-16` `SpeedGear` 枚举 5 名（VERY_SLOW..VERY_FAST）；`motion_executor.py:46-53` `MOTION_PROFILES` 用裸字符串重复同 5 名；`robot_server.py:40,233` 协议侧已用 `normalize_speed_gear` 复用底座，但 sim 侧时长表仍裸字符串——合法挡位名集合两处可漂移。

**修复**：`MOTION_PROFILES` 键对齐 `SpeedGear`（表内 sim 专属时长/速度值保留）；查表前先经 `SpeedGear` 归一。

---

### #522 — probe_host 计算逻辑重复（Low）

**证据（已闭环）**：`cli.py:60` `probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host`（:62-64 打印用）；`runner.py:57-59` `SimEndpoints.probe_host` property 同逻辑（:63 `panel_url` 复用 property）。

**修复**：`cli.py` 复用 `SimEndpoints.probe_host`（构造 `SimEndpoints` 后取属性）或抽模块级共享函数。

---

### #523 — entities 反向依赖 mount 取默认值（Low-Medium）

**证据（已闭环）**：`entities.py:16` `from simulator.mount import CAMERA_DX_DEFAULT`；`:177` `ToolHead.camera_dx: float = CAMERA_DX_DEFAULT`；`mount.py:38` `CAMERA_DX_DEFAULT = 0.10`（占位值，待真机实测）。

**现象**：纯数据层反向依赖配置加载层——`entities` 不该知道"默认值住在配置模块"。

**修复**：`CAMERA_DX_DEFAULT` 定义移到 `entities.py`（与 ToolHead 同处），`mount.py` 改为从 `entities` 引用（`mount → entities` 加载器依赖数据模型，方向合理）；`mount` 只做 YAML 覆盖加载。验证：grep 确认 `entities.py` 无 `from simulator.mount import`。

---

## 3. 中立底座（robot_protocol）设计与修改确认 —— 重点章节

> 回应"关于中立模块的设计与修改再次确认一下"。

### 3.1 现状（已闭环核实）

`src/robot_protocol/`（中立底座包，ADR 0017）共 3 个文件：`__init__.py`、`pose.py`、`speed.py`。

`pose.py` 现有协议原语（行号实测）：
- 值类型 `RobotPose`（:26，含线路序列化 `to_command_args`/`from_command_string`/`to_dict`/`from_dict` 与 `rx/ry/rz` 属性）
- `quaternion_to_rpy`（:91）/ `rpy_to_quaternion`（:109）/ `normalize_quaternion`（:121）/ `quaternion_angle_deg`（:135）/ `quaternion_multiply`（:143）/ `quaternion_inverse`（:158）/ `rotate_vector`（:163）

`speed.py`：`SpeedGear` 五挡枚举（:9-16）+ `normalize_speed_gear` + `PickPlaceSpeeds`。

**缺失**：`slerp`（四元数球面插值）、`quaternion_to_rotation_matrix`（显式 3×3 旋转矩阵返回）。

### 3.2 "transform/ 好像已经删除了" —— 确认属实

- 源码确实已删：commit `59e0b7e`「重构: transform 包内联消灭，camera_to_robot 三行算术并入 VmDetectAdapter（#424）」；ADR 0017 第 6 行点名 #424 删除 `transform/`。
- 目录只剩 `__pycache__/*.pyc`（编译残留，不参与构建），全仓无任何 import。
- **但 `motion_executor.py:14/76` 注释仍引用它 → 失效注释（#518）**。

### 3.3 "只读复用、不修改"的来源与范围

- 该表述出现在 **ADR 0019 的关联段**："ADR 0017（robot_protocol 中立底座维持只读复用、不修改）"——是**物理重构期**（issue #444 那批票）的范围性约束，防止重构时顺手改底座牵连 Agent 侧。
- ADR 0017 本体**没有**"永不修改"字样；相反，其决策 1 明确底座承载"完整四元数/RPY 数学原语"，`pose.py` 模块 docstring 同样自述"四元数/RPY 数学原语"属协议原语，CONTEXT.md「协议原语」术语 = "位姿值类型 RobotPose、四元数/RPY 姿态数学、五挡速度表 SpeedGear"。

### 3.4 结论：slerp/旋转矩阵属于底座该有的原语

- **属于**：按底座自己的章程（ADR 0017 决策 1 + pose.py docstring + CONTEXT.md 术语），四元数姿态数学原语就是底座的范围。slerp 是"完整四元数数学原语"里明确缺失的一块。
- **修改方式建议"纯增量"**：只**新增** `slerp(q0, q1, t)` 与 `quaternion_to_rotation_matrix(q)`，不改任何既有原语的行为/签名 → 向后兼容，不破坏 Agent 侧 23 文件 127 处消费点（ADR 0017 决策 2 改过的那批）。
- **收益**：消除"底座缺 → 消费方手写 → 下一份消费方再手写"的扩散。实测全仓已有 3 处同类旋转数学：
  - `src/simulator/camera.py:32` `quaternion_to_rotation_matrix`（docstring 自述 calibration 有私有副本故写最小实现）
  - `src/embodied_agent/calibration/tool_tip.py:46` `_rotation_matrix`
  - `robot_protocol.pose.rotate_vector`（:163-176）内部亦内联同一旋转矩阵
- **分级落地**：
  - **最低要求（不改中立底座）**：#518 本地清理（改失效注释 + `_quaternion_angle` 去重），`_slerp` 保留并注明底座缺它。
  - **推荐（契约级）**：#517 向底座纯增量补 slerp/旋转矩阵原语，motion_executor/camera/calibration 删本地实现改复用。这需要一次评审拍板（issue 已标 `needs-triage`）。

---

## 4. 实施顺序建议

1. **#518（本地清理）**：零风险、最小改动、先清失效引用——立即可做。
2. **#514（常量下沉）**：真摩擦最大、风险最低、有 ADR 0019 决策 9 先例——优先修。
3. **#516（映射归属）** + **#515（TCP 基类）**：中风险，测试已锁契约，可并行。
4. **#517（中立底座增补）**：契约级，单独评审后做；做完顺带收敛 #521（挡位名）。
5. **#519（子包重组）**：churn 最大，最后作为一次性目录整理单独做。
6. **#520** 不实施（决策记录）；**#522/#523** 顺手修。

---

## 5. 关联 issue 与 PR

- 本评审文档与 HTML 报告随 PR（building 分支）入库。
- 10 条发现各建独立 issue：#514–#523，修复按 issue 逐个推进（sim 分支在 worktree `D:\code\Embodied-Intelligence-sim` 完成，PR 到 `sim`）。
- 修复完成后按仓库规则给对应 issue 打 `completed` 标签（代码合入后），合入 `main` 时关闭。
