# 2026-09-02 迁移触发条件一次性保证（issue #1046）

## 变更点

- `src/embodied_agent/calibration/placement/migration.py`：迁移补「已迁移代际」边界——
  journal 携带迁移后完整指纹（`new_fingerprints`），`_plan()` 在解析当前指纹后先与代际比对，
  一致即返回 None（当前世界已是迁移后世界，新采调试样本不再折算）；`_execute()` 写审计时
  随附 `new_fingerprints`（补完路径同样生效，journal 终态携带、崩溃恢复不丢代际）。
- `src/embodied_agent/calibration/placement/correction.py`：`PlacementCorrectionStore` 新增
  `load_migration_generation()`（读 `migration.json` 审计的代际字段；未迁移/旧格式审计返回 None，
  文件损坏按既有口径抛错不兜底）。
- `tests/embodied_agent/calibration/test_placement_migration.py`：两条回归——
  迁移后落新调试样本（绑迁移后指纹、纯 yaw/XY 棘轮形态）再跑返回 None 且学习 yaw/推压/高度不变；
  重测垂直度（跨代际）后新样本按既有判据正常折算（代际不误拦存量重建）。
- 模块/测试 AGENTS.md 词条同步（calibration 两处 + tests/calibration 一处）。

## 问题核实结论

#1046 属实：`_plan()` 触发判据（当前指纹下存在活跃非恒等 ΔT_mean）对「迁移前存量」与
「迁移后新采调试样本」不可区分——调试页样本与迁移检测共用同一 `resolve_calibration_fingerprints`
口径，迁移后新样本重启即再触发折算。纯 yaw/XY 残差（现场最常见）下二次迁移不翻指纹、
样本不失效，形成每次重启叠加一次的棘轮。证伪测试在修复前确为红
（`test_post_migration_debug_sample_not_migrated_again`，audit 非 None 且 plan 增量重复）。

设计取舍：代际标记与 journal 原子性（#1047）正交——journal 管崩溃补完，代际管触发边界，
互不依赖；指纹变化（重测垂直度/相机模型/杯尖）后代际不一致走既有判据，旧代际样本已按
失效链自动作废，跨代际迁移等价于存量重建（非双重计数），无需业务口径取舍。

## 测试结果

- `uv run pytest tests/embodied_agent/calibration/test_placement_migration.py -v`：24 passed
  （含既有 journal 恢复三断点、幂等等全部用例）。
- CI 等效门禁（CI 临时关闭，本地兜底）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：377 files already formatted
  - `uv run ruff check ...`：All checks passed
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1782 passed, 17 skipped（既有 skip，与本改动无关）

## 遗留

- 旧版审计（#1046 之前格式）无代际字段返回 None：升级后首启走既有判据，行为与修复前
  一致不会更糟；#1250 未发布，无真实生产过渡窗口。
- #1048（一次性迁移模块的删除时限声明）未在本票处理。

## 评审补充（PR #1267 评审 P2）

- `src/embodied_agent/calibration/placement/migration.py`：`_load_journal` 补
  `new_fingerprints` 为 dict 的 schema 校验（抛描述性 ValueError）——旧格式 journal
  （#1250 中途崩溃残留、无该字段）升级 #1046 后重启在加载阶段即可判定错误，而非
  `_execute` 阶段裸 KeyError；`run()` docstring 补代际分支一句说明。
- `tests/embodied_agent/calibration/test_placement_migration.py`：恢复测试补逐值断言
  `audit["new_fingerprints"] == journal["new_fingerprints"]`（补完路径不丢代际）；
  新增 `test_legacy_journal_without_generation_rejected`（旧格式 journal 走公开入口
  `run_placement_migration` 被拒）。

## 评审补充测试结果

- `uv run pytest tests/embodied_agent/calibration/test_placement_migration.py -v`：25 passed。
- `uv run ruff format --check` / `ruff check`：All checks passed。
- 全量门禁 `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1783 passed, 17 skipped。
