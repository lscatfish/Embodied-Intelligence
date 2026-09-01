# 2026-09-01 布局存档数值校验拒绝 NaN/Inf（issue #1103）

## 变更点

- `src/simulator/store/layout_store.py`：`_num` 在类型判定后增加 `math.isfinite` 闸门——`.nan`/`.inf` 存档此前通过全部 schema 校验直达 `apply_layout` → `physics.set_pose` 直写 `data.qpos`，NaN 静默污染引擎刚体位姿（物理爆值保存的毒档每次恢复都重现坏世界且无报错）；现非有限值抛 `SimulatorError` 带文件路径与字段名，维持 #507「损坏存档 → 载入报错明确」契约，不新增兜底/恢复逻辑。`load_data` docstring 校验清单同步。
- `tests/simulator/test_layout_store.py`：新增 `test_load_data_non_finite_number_rejected` 参数化用例（workbench/tray/方块 pose3d/任务卡四通道 × `.nan`/`.inf`/`-.inf`，load→改→dump 回写不依赖默认布局具体数值），与 bool 数值拒绝用例并列。

## 测试结果

- `uv run pytest tests/simulator/test_layout_store.py -v`：34 passed（新增 12）
- `uv run pytest tests/simulator/test_panel_layouts.py -q`：10 passed
- ruff check / format：通过

## 遗留

- save 侧不拦 NaN（引擎爆值时保存仍会产出 `.nan` 毒档，但此后每次载入都会带路径明确报错、启动恢复回默认布局，不再是静默故障）；如需保存期 fail-fast 另开票。
