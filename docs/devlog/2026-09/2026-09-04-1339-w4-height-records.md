# 2026-09-04 #1339-W4：高度域遗留收口——HeightSourceChange 全链路零生产落盘 + 任务报告缺补测/重置次数字段（#1369 / #1374）

## 背景

#1339 总决赛施工 W4 高度域收口两个遗留：

- **#1369**：`EvidenceStore.save_height_source_changes` 已交付但无生产调用方；`BlockHeightService.request_mode` 每次构造 `HeightSourceChange` 但无会话级聚合通道，模式变更证据从未随任务落盘。
- **#1374**：任务报告高度档案缺「补测（remeasure）/重建（rebuild）」次数字段——裁判换块/重摆后 `ensure_instance` 补测与 `_measure_with_recovery` 换新实例重建是装配前置的关键次数，报告无从体现。

施工依据：issue #1379 评论区「施工范围补充：并入 #1369、#1374」+ 两 issue 原文。

## 计数口径（#1374 定稿，逐字执行）

- **补测（remeasure）**：实际因缺档/失效调用 `ensure_instance` 并发起新测量计一次——`ensure_instance` 中 `_valid_record_for` 返回 None 且走到重建测量的分支，每次 ensure_instance 调用至多计 1 次（内部重试不重复计）。
- **重建（rebuild）**：身份连续性失效后建立替代 canonical 实例并重新建档计一次——`_measure_with_recovery` 中 `_replacement_instance` 成功换到新实例后的重新建档。开局 `build()` 与补测 `ensure_instance` 共用该路径，重建不分开局/补测，一律计数；计数记在**替代后的新实例 instance_id** 名下（新实例是最终档案持有者）。
- **不计数**：普通重观测、遮挡（occluded）、同实例移动（moved 后仍有同 id 档案的场景）、已有 VALID 档案的 ensure_instance 直接返回。

## 改动内容

### 生产链路

- `agent/height/models.py`：
  - 新增 `@dataclass(frozen=True) class HeightRemeasureCount`：`instance_id`/`color`/`remeasures`/`rebuilds`；
  - `HeightSessionSnapshot` 末尾追加两个**可缺省字段**（不破坏既有构造与测试）：`source_changes: tuple[HeightSourceChange, ...] = ()`（本会话全部模式变更记录，追加序）、`remeasure_counts: tuple[HeightRemeasureCount, ...] = ()`（按 instance_id 插入序）；docstring 注明来源 issue。
- `agent/height/service.py`（`BlockHeightService`）：
  - `_SessionState` 新增 `source_changes: list[HeightSourceChange]` 与 `remeasure_counts: dict[str, HeightRemeasureCount]`（start_session 初始化为空，新会话清零聚合通道）；
  - `request_mode`：**有会话时**每次构造出的 `HeightSourceChange`（全部返回路径：空闲立即生效/步骤中 pending/已在待生效队列/重申取消 pending/模式未变化）追加进 `session.source_changes` 后返回原对象；无会话（进程级切换）无处聚合，不追加（session_id=None 的变更不落会话，docstring 写明）；
  - `snapshot()` 导出两新字段（tuple 化）；
  - 新增公开方法 `record_remeasure(self, *, session_id, instance_id, color, kind: Literal["remeasure", "rebuild"]) -> None`：对应计数 +1（无条目先建，参照 `record_manual_consumption` 的 dict 拷贝替换模式）；无会话抛 RuntimeError（与 `_require_session` 一致）；
  - start_session docstring 补「新会话清零聚合通道」。
- `agent/height/builder.py`（`BlockHeightCatalogBuilder`）：
  - `ensure_instance`：`_valid_record_for` 返回 None 后、调用 `_measure_with_recovery` 前调 `record_remeasure(..., instance_id=instance_id, color=instance.color, kind="remeasure")`；观察链找不到实例抛 ValueError 的路径不计（未发起测量）；
  - `_measure_with_recovery`：`_replacement_instance` 返回非 None（成功换替代实例）后、对 `current` 重新 `_measure_once` 前调 `record_remeasure(..., instance_id=current.instance_id, color=current.color, kind="rebuild")`；
  - 两方法 docstring 补计数口径。
- `agent/tasks/assembly/task.py`（`AssemblyTaskRunner`）：
  - `start()` finally 段（`save_height_catalog` 同批，紧随其后）：`ctx.evidence.save_height_source_changes(session_id=session_id, changes=final_snapshot.source_changes)`——**始终落盘**（空 changes 也落，证明本局无模式切换）；构造器新增 `self._final_source_changes`/`self._final_remeasure_counts` 缓存字段（终态快照在 end_session 前缓存，初始化为 `()`）；
  - `_height_report_records`：每实例记录追加 `"remeasure_count"`/`"rebuild_count"` 两键（从 `self._final_remeasure_counts` 按 instance_id 查，缺省 0）；MANUAL 消费记录同样带两键、恒 0。
- `agent/AGENTS.md`：height/evidence/task 三段同步一句（聚合通道、补测/重建计数、finally 落盘证据）。

### 测试

- `tests/embodied_agent/agent/height/test_service.py`：新增会话内连续 N 次模式切换 → `snapshot.source_changes` 长度 N 且顺序一致；「模式未变化」也计入（合法变更记录）；步骤中 pending/重申取消 pending/模式未变化追加序；无会话切换不进任何快照；新会话清零；`record_remeasure` 双键各自累计、按 instance_id 插入序、无会话抛 RuntimeError。
- `tests/embodied_agent/agent/height/test_builder.py`：缺档 ensure_instance 发起测量计 1 remeasure；`_replacement_instance` 换实例成功计 1 rebuild 且记在新实例名下（旧实例不记）；已有 VALID 档案的 ensure_instance 不计任何数；ensure_instance 实例缺失抛 ValueError 路径不计。
- `tests/embodied_agent/agent/test_agent_flow.py`：报告 height_records 逐条含 `remeasure_count`/`rebuild_count` 键；finally 后 `data/evidence`（tmp root）存在 `height_source_changes_{session[:8]}_*.json`；无变更会话也落盘（changes 空数组）；本局发生模式切换（开局两次语音切换，经公开 `request_mode` 聚合）证据含本局变更。

## 测试结果

- `uv run ruff format src/ tests/`：1 文件被 format（service.py 长行折行）；
- `uv run ruff check src/ tests/`：全过；
- `uv run pytest tests/ -v`：见下方交付报告（全量全绿，含新增用例）。

## 遗留 / 下一步

- 计数口径与报告字段如需 GUI 展示，归后续 frontend 面板（本单只落证据/报告 JSON）；
- 无会话进程级切换的证据口径：仍不落任何会话（#1369 docstring 已写明），如需全量变更审计留待后续 issue。

## 追加（#1339-W4 双轴评审打回修复）

### 背景

W4 双轴评审（`.scratch/reviews/1339-w4h-spec.md` / `1339-w4h-standards.md`）：Spec 轴打回（P2×2），Standards 轴通过（P2×1、P3×3 建议随收口处理）。修复清单按主代理指令执行。

### 修复项

- **Spec-P2（SP-01）重建计数同实例越界**：`builder._measure_with_recovery` 计数前先捕获 `previous = current`，仅当 `_replacement_instance` 返回的替代实例 `current.instance_id != previous.instance_id`（真正换身份）才调 `record_remeasure(kind="rebuild")`；同 id 续测不计数（普通重观测/短暂遮挡后轨迹未断场景）。docstring 补判定依据，并明示计数挂钩时点为「替代实例建立」（SP-03 注释项）。
- **P2（SP-02/ST-01）「已在待生效队列」聚合断言缺口**：`test_service.py` 补 `test_source_changes_counts_already_pending`——步骤中重复请求同一 pending 模式，第二次返回 `applied=False`、reason「已在待生效队列」、`snapshot.source_changes` 含两条（追加序）、pending 不变。
- **顺手修（ST-02）死状态**：删除 `task.py` 只写不读的 `_final_source_changes` 字段（证据落盘直接消费 `final_snapshot.source_changes`，保持单源）；构造器注释同步。
- **顺手修（ST-04）模块 docstring**：`service.py` 模块 docstring 补模式变更会话聚合（#1369）与补测/重建计数（#1374）职责一句。
- **顺手修（ST-03 聚合写法收敛）**：修复 SP-01 在 builder.py，与 service.py 三处内联聚合写法不同区域，按指令**不动、登记**（见遗留）。

### 测试

- builder 补 `test_same_instance_reobserve_no_rebuild_count`（inconsistent 后重观测仍同实例 → rebuild=0）；`test_inconsistent_recovery_exhausted_marks_unresolved` 补 rebuild 计数为 0 断言（同 id 反复重测耗尽场景）。
- `uv run ruff format/check src/ tests/` 全过；`uv run pytest tests/embodied_agent/agent/ -k "height or task2 or agent_flow" -v`：**176 passed**（含新增 2 用例）。

### 登记遗留（不修）

- SP-03：重建计数挂钩「替代实例建立」而非「建档成功」（保守口径维持，注释已明示）。
- SP-04：`save_height_catalog` 写盘失败时 `save_height_source_changes` 不落的边界（两处写盘同为不可恢复故障路径，异常整体传播、会话已先收口，不静默）。
- ST-03：request_mode 五路径聚合写法未收敛为单一辅助（不同区域，登记）。
- ST-04 附注：`record_remeasure` 非法 kind 无运行时校验（仅类型契约 Literal，未加 ValueError——不属必须修复项）。
