# 2026-09-02 迁移 journal 化：ΔT_mean 折算迁移原子补完（issue #1047）

## 改动点

`run_placement_migration` 原为三步独立落盘（垂直度 ΔR → 补偿经验 → 高度偏移 + 审计），步骤 1 落盘即翻转垂直度指纹；任一步间崩溃后重启，`current_correction(新指纹)` 恒等短路使迁移永不重跑，尚未落盘的推压/yaw/高度折算值静默永久丢失——违反 ADR 0013 决策 1「迁移必须原子完成并以新指纹一次性绑定，防止标定失效链半路清掉迁移值」；模块 docstring 自述的「指纹链保证原子性」只保证不错施、不保证不丢值，表述失实一并修正。

修复（迁移意图 journal，复用 atomic_io 原子写）：

- `verticality/math.py`：`VerticalityStore.fingerprint_for(quaternion, reference)` 公开方法——指纹内容组装唯一来源，迁移落盘前预测终态指纹（构造按新指纹绑定的经验终态），与落盘后 `fingerprint()` 严格同源；`fingerprint()` 改为其消费方。
- `placement/correction.py`：`PlacementCorrectionStore.migration_journal_path`（`placement_correction/migration_journal.json`，与迁移审计同目录）。
- `placement/migration.py`：编排收敛为 `PlacementMigrationService`（`run_placement_migration` 保留原签名作薄委托，cli 零改动）。`run()`：磁盘存在未完成 journal → 跳过检测按终态补完；否则检测存量 ΔT_mean，需要迁移时先把**全部终态折算目标**（新 ΔR + reference + 预测指纹、按新指纹绑定的迁移后经验 payload、高度偏移、审计）连同步骤位图经 `write_json_verified` 落盘，再依次执行三步（每步完成即置位图回写 journal），全部完成后写审计、清 journal。三步均为终态覆盖写（幂等，不重算叠加）；步骤 1 落盘后校验真值指纹与 journal 预测一致（防经验绑定失效，写后校验语义）。恢复路径审计带 `completed_from_journal: True`。journal 损坏/版本不符直接抛错不兜底。
- `calibration/AGENTS.md` 同步 migration/verticality 条目。

范围界定：#1046（迁移触发条件）不在本票范围，检测条件原样迁移未改；断言逻辑与折算数学零改动。

## 测试结果

- `tests/embodied_agent/calibration/test_placement_migration.py`：21 passed（原 17 全绿 + 新增 4 个 journal 用例：三步前 journal 先行落盘、崩溃点 A/B/C 注入崩溃后重启补完、终态与完整迁移逐位一致无二次叠加）。
- CI 等效门禁（CI 临时关闭，本地对照 ci.yml python job）：`ruff format --check` 376 files OK；`ruff check` All checks passed；`pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` 全绿。

## 评审补充（PR #1250 双轴评审 P2-1/P2-2）

- **P2-1（预测四元数归一化对齐）**：`_plan` 中 `new_quaternion` 显式 `normalize_quaternion(new_delta_r.quaternion)`（二次归一化字节入 journal），且预测指纹基于 `normalize_quaternion(new_quaternion)`——即 `_execute` 经 `RigidCorrection.__post_init__` 再归一化后的真实落盘字节。数值验证：若只做字面一行修复（journal 二次归一化、预测仍用 journal 字节），随机单位四元数仍有 ~1.1% 指纹不匹配（`_execute` 的再归一化所致）；完整对齐后 30 万样本 0 不匹配——严格消除 `normalize_quaternion` 非幂等引发的理论误报。
- **P2-2（指纹校验失败分支补测）**：新增 `_CorruptVerticalitySave` fake（save 落盘篡改 qz 分量，只伪造 I/O）+ `test_fingerprint_mismatch_raises_value_error_and_keeps_journal`——断言步骤 1 后 `ValueError` 抛出且步骤位图不前进、审计不落盘。
- P2-3（journal payload 键校验）与 P3（审计标记语义）本次不做，评审判定留后续。

测试结果：`test_placement_migration.py` 22 passed（原 21 + 新增 1）；`ruff format --check` / `ruff check` 全绿；`pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` 1736 passed / 21 skipped。

## 遗留问题

- #331 评论回写实际取舍结论（方案落档）由主控收口时执行。
- #1046（同文件迁移触发条件）、#1048（一次性迁移删除时限）为独立后续票。
