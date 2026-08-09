# 2026-08-09 任务二工作区 aggregate（issue #311）

## 背景（母票 #297 第 4 票）

母票 #297 把「趋向智能」里程碑拆成四票串行：1→4→2→3。issue #311 是第 4 票，负责把任务二运行时的台面状态收编为一个受控 aggregate。

改造前，`WorldState` 以四个公开可变 dict/list 暴露在 `VisionService` 内部：

- `placed`、`placed_positions`、`mapped`、`mapped_frame_angles`

这些字段被 `src/` 36 处、`tests/` 百余处直接断言内部结构。问题不仅是「宽接口」：

- 台面模型（见 CONTEXT.md 术语表）与视觉服务耦合，VisionService 既观测又持有任务状态；
- 板位姿跟随的「触发 → 全板观测 → 估计 M → 更新先验/补偿」流程拆在 `BoardPoseFollower` 与 `WorldState` 之间，提交顺序（先持久化补偿经验，再发布内存先验）无法在一个对象内保证；
- 建图站位、区域概念与颜色标定档案混在一起，加站位需要改代码；
- 任务卡与颜色检测策略不该进入台面模型，但旧结构没有显式边界。

## 2026-08-09 grilling 共识（与维护者逐议题拍板）

1. **台面模型场景**：台面即模型；区域概念消失；任务卡不进模型。
2. **纯几何配准三件套**：标定层 + 法兰位姿 + 基坐标合并。禁止图像特征点。
3. **标定层绑物理平面，不绑站位**：同 Z、同姿态、纯 XY 平移的站位，经「观察位 XY 补偿」复用同一标定层；XY 平移无上限，守卫为 ΔZ≤5mm、旋转≤1°。逐站位独立的只有颜色标定档案。
4. **B 路线**：行为不变，接口按清单形状预留（`prior_positions` 返回 tuple，为后续清单语义留位置）。

## 本次修改了哪些文件

源码：

- `src/embodied_agent/agent/workspace.py`（新增）
- `src/embodied_agent/agent/context.py`
- `src/embodied_agent/agent/tasks/assembly_step.py`
- `src/embodied_agent/agent/tasks/assembly_task.py`
- `src/embodied_agent/agent/tasks/assembly_position_prior.py`
- `src/embodied_agent/agent/tasks/board_follow.py`
- `src/embodied_agent/vision/service.py`

测试：

- `tests/agent/test_workspace.py`（新增）
- `tests/agent/test_board_follow.py`（适配）
- `tests/agent/test_assembly_position_prior.py`（适配）
- `tests/agent/test_assembly_step.py`（适配）
- `tests/agent/test_assembly_task.py`（适配）
- `tests/replay/test_e2e_replay.py`（无行为变化，继续通过）

文档：

- `AGENTS.md`
- `docs/design/03-vision.md`
- `docs/design/07-agent.md`
- `src/embodied_agent/agent/AGENTS.md`
- `src/embodied_agent/vision/AGENTS.md`
- 本日志：`docs/devlog/2026-08/2026-08-09-issue311-workspace-aggregate.md`

## 新增/变更的功能点

### 任务二工作区 aggregate：`AssemblyWorkspace`

新增 `src/embodied_agent/agent/workspace.py`，作为台面模型的唯一 owner，统一拥有五类运行场景：

1. **开局建图**：`record_mapping` 写入建图先验（位置 + 可选框角建档）。
2. **开局对齐**：`align_at_game_start` 把建图后 T_ 槽位 constellation 与补偿经验中的板位姿锚点比对，纯计算无运动；不可重建时显式 `FAILED`。
3. **局中单步支撑**：
   - 占用查询 `is_tray_occupied`、公开查询 `placement_of`；
   - 已放置位置作为「就近排除集」`placed_exclusions` / `is_near_placed`；
   - 记录放置结果 `record_placement`：复检 `FAILED` 只记占用保护、不记位置，避免毒化排除集（issue #273 已修复失败也毒化的问题）。
4. **板跟随裁决**：
   - `follow_trigger`：三信号判定（同色多候选歧义、位置偏离先验超 25 mm、框角跳变超 3°）。
   - `follow_board`：触发后全板观测估计 M，对选中槽身份做交叉验证，返回 `FOLLOW`/`ABORT` + 目标槽位。
5. **提交顺序**：`commit_board_follow` 保证「补偿持久化成功后才发布内存先验」；写盘失败返回 `False`，内存不动，两侧一致停在旧世界。

### `BoardPoseFollower` 收编为单口 `resolve`

`src/embodied_agent/agent/tasks/board_follow.py`：

- 裁决与提交全部迁到 `AssemblyWorkspace`。
- 本对象只剩观测 I/O 编排（亮灯 / 取位姿 / 一帧六色全检）与托盘对象映射。
- 唯一公开入口：`resolve(target_color, tray, selection) -> BoardFollowOutcome | None`。
- `AssemblyStepExecutor` 消费「继续/中止 + 目标托盘」，不再驱动两阶段 interface。

### VisionService 解耦

`src/embodied_agent/vision/service.py`：

- 删除 `WorldState` 相关表述；VisionService 只观测、不持有任务状态。
- `find_block_detailed` / `find_tray_detailed` 新增 `hint_xy` 与 `exclude_near` 参数：
  - `hint_xy`：建图先验作为消歧 hint（清单语义形状，现行实现恰为 0 或 1 个）。
  - `exclude_near`：调用方排除点（任务二已放置位置、补偿会话本会话已放置落点等），走同一条 20 mm 就近排除（`DISAMBIGUATE_THRESHOLD_M`）。
- 排除状态各归各：视觉不再维护 `placed_positions`，完全由调用方传入。

### 建图站位配置化：`MappingStation`

`src/embodied_agent/agent/tasks/assembly_position_prior.py`：

- 新增 `MappingStation` dataclass：示教点位 + 标定属主观察位 + 检测类别。
- 默认站位 `DEFAULT_MAPPING_STATIONS` 与现行 3 点采样行为一致；未示教站位自动跳过，重复站位 20 mm 去重。
- 站位集合是数据不是代码：同 Z、同姿态、纯 XY 平移的站位经观察位 XY 补偿复用标定层；现场加站位只需示教点位 + 改配置，不动代码。

### `AgentContext` 字段迁移

`src/embodied_agent/agent/context.py`：

- `world: WorldState` 改为 `workspace: AssemblyWorkspace`。
- `board_follow: BoardPoseFollower | None` 保留，cli 装配后注入；`None` 表示无触发器（旧行为）。

### 单步/任务对象适配

`src/embodied_agent/agent/tasks/assembly_step.py`：

- 调用 `ctx.workspace.*` 替代原 `ctx.world.*`。
- 板位姿跟随调用 `follower.resolve(...)` 单口，消费裁决结果。
- 定位时把 `hint_xy` 与 `exclude_near` 显式传入 `find_block_detailed` / `find_tray_detailed`。

`src/embodied_agent/agent/tasks/assembly_task.py`：

- 新一局调用 `ctx.workspace.reset_game()`。
- 开局建图后调用 `ctx.workspace.align_at_game_start()` 做锚点比对。
- 板位姿跟随中止原因新增 `persist_failed` 播报文案。

## 测试迁移

- **机械翻译、意图不改**：把原对 `world.placed` / `world.placed_positions` / `world.mapped` / `world.mapped_frame_angles` 的直接断言，迁移为对 `workspace` 等价公开方法的断言；4 个子代理批量迁移 + 主会话抽查。
- **新增 `placement_of` 公开查询的裁决过程**：在 `test_workspace.py` 中覆盖「方块色 → 托盘色」查询、占用检查、排除集、建图先验写入、框角建档、板变换应用等。
- 全量回归：replay e2e 零变化通过。

## 测试结果

- 全量：`uv run pytest tests/ -q` → `1312 passed, 2 skipped`（含 `tests/replay` e2e）。
- `uv run ruff check src/ tests/`：通过。
- `uv run ruff format --check src/ tests/`：通过。

## 后续票

- **issue #315**：会话内板跟随人工确认续学（当 `align_at_game_start` 返回 `FAILED` 或 `follow_board` 触发异常时，提供人工确认入口继续学习）。
- **issue #316**：清单语义（里程碑 A）——`prior_positions` 返回多个先验、任务卡解析出的清单与台面模型对齐。
- **大里程碑「趋向智能」**：在前四票基础上整合感知-决策闭环。
