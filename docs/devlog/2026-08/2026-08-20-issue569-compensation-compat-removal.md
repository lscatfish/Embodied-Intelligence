# 2026-08-20 删除放置补偿旧版本（v1-v7）兼容代码（issue #569）

分支：`chore/569-drop-compensation-legacy-compat`

## 背景

`PlacementCompensationStore.load_state()` 历史承担两类旧版本兼容：v1-v3 备份清零、v4-v7 迁移写回。
这些迁移链（`_migrate_v4`/`_migrate_v5`/`_migrate_v6`/`_migrate_v7` 与 `_anchor_from_payload` 辅助）
只服务从未有现场的旧经验文件，随 issue #566（ADR 0021）v8 定型后已无继续维护价值，按 issue #569
整体删除，改为「非 v8 加载即报错」。

## 修改文件

- `src/embodied_agent/calibration/compensation_store.py`
- `tests/embodied_agent/agent/test_compensation_store.py`
- `src/embodied_agent/calibration/AGENTS.md`（代码与文档同步，强制）

## 功能点变更

### compensation_store.py

- 删除常量 `_LEGACY_SCHEMA_VERSIONS_CLEAR = (1, 2, 3)` 与 `_SCHEMA_VERSIONS_READABLE`。
- 删除迁移函数 `_migrate_v4`/`_migrate_v5`/`_migrate_v6`/`_migrate_v7` 与辅助函数 `_anchor_from_payload`。
- `load_state()` 版本检查收敛：文件存在则解析，非 dict 或 `schema_version != COMPENSATION_SCHEMA_VERSION` 即抛 `ValueError`；
  删除 v1-v3 备份清零分支与 v4-v7 迁移调度分支（含 backup/replace/copyfile/save_state 迁移写回逻辑）。
- 报错文案升级：由「不支持的放置补偿经验格式」改为含实际 schema_version、文件路径（`self.experience_path`）
  与处置动作（「请删除该文件后重新学习补偿」，引用 issue #569）的完整提示。
- 头部注释块替换：v1-v7 迁移史大注释删除，保留 `COMPENSATION_SCHEMA_VERSION = 8` 并加一句「仅支持 v8；旧版本（v1-v7）兼容已删除（issue #569），非 v8 文件加载即报错」。
- 清理导入：`mean_frame_angle_deg`（仅迁移链用）删除；`wrap_yaw_deviation_deg` 仍被 `board_yaw_deviation` 使用，保留；`shutil`/`datetime` 仍被会话目录/图片复制使用，保留。
- 不动：`load_session_marker` 的 `discard_stale=True`（issue #399 有意保留的参数化）、`_estimator_slot` 字段缺省语义、`ExperienceState` 全部方法、`COMPENSATION_SCHEMA_VERSION = 8` 数值。

### 行为变化

- 旧版本经验文件：由「备份清零（v1-v3）/ 备份迁移写回（v4-v7）」改为「加载即抛 ValueError」，文件原样保留在磁盘上，由用户删除后重新学习补偿。

### test_compensation_store.py

- 删除 8 个迁移测试：`test_legacy_v1_experience_auto_cleared`、`test_legacy_v2_experience_auto_cleared`、
  `test_v4_world_experience_is_backed_up_and_cleared_but_keeps_board_pose`、`test_v5_double_layer_yaw_merged_into_shared_yaw`、
  `test_v5_empty_trays_migrate_to_zero_shared_yaw`、`test_v6_migrates_to_v8_with_gate_fields_defaulted`、
  `test_v7_migrates_to_v8_with_algorithm_names`、`test_wraps_flat_slots_with_algorithm_names`（连带删除 `TestMigrateV7` 类与 `_migrate_v7` import）。
- 新增 1 个测试 `test_old_schema_experience_raises`：合法形状 v7 payload 写入 experience.json，断言 `load_state()` 抛 `ValueError`
  且文案含 schema_version=7 与「旧版本兼容已删除」。
- 保留：`test_legacy_v1_session_marker_discarded`、`test_legacy_v2_session_marker_discarded`（测保留的 `discard_stale` 语义）及全部其余测试（含 `test_unknown_schema_raises`）。

### calibration/AGENTS.md

- `compensation_store.py` 条目：v1-v7 迁移描述整段替换为「仅支持 v8，旧版本（v1-v7）兼容已删除（issue #569），非 v8 文件加载即报错」。
- `compensation_estimator.py` 条目：过时措辞「与迁移链」删除。

## 测试结果

- `uv run pytest tests/ -v`：1822 passed / 24 skipped / 0 failed（24 个 skip 均为既有环境依赖：LM Studio 离线、KWS/TTS/ASR 模型缺失，与本次改动无关）。
- `uv run ruff check src/ tests/`：All checks passed。

## 遗留问题 / 下一步

- 全仓仍可能存在其他模块内部的相似「旧版本兼容/迁移」模式（如 placement 迁移审计、homography 层迁移等），
  本次仅按 issue #569 收敛放置补偿一处；相似模式扫描另行开 issue，由主会话跟进。
