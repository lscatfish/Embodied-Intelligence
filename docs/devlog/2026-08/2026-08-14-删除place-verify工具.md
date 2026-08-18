# 2026-08-14 删除 tools/place_verify（issue #419）

## 修改文件

- `tools/place_verify/`（整目录删除：main.py / verify_session.py / analysis.py / angle_ab_recheck.py / diagnose_tray_frame_null.py / README.md / tests/）
- `tools/AGENTS.md`：工具清单地图删除 `place_verify/` 行
- `tools/README.md`：工具列表删除 `place_verify/` 行

## 变更功能点

- 按 issue #419 决定：`tools/place_verify/`（#331 遗留损坏，22 个测试全红、基线既有，不修复）整目录删除。
- 删除前核实引用面：`src/` 零引用（src 禁静态 import tools，grep 确认）；tests/ 零引用；tools/ 其他工具零互相 import；根 AGENTS.md 无提及；docs/ 下仅历史开发日志与归档文档提及（不改，属于历史记录）。

## 行为变化声明

- `tools/place_verify` 放置后复检测量工具及其实时/离线 A/B 脚本退役。仓库不再收集 tools/ 下 place_verify 相关测试，`uv run pytest tools/ -q` 无残留收集项。

## 测试结果

- `uv run pytest tools/ -q`：85 passed（无 place_verify 残留）
- `uv run pytest tests/ -q`：1517 passed, 16 skipped（#391 合并验证）
- `uv run ruff check src/ tests/ tools/` 与 `ruff format --check`：通过

## 遗留问题

- 历史数据 `data/place_verify/`（gitignore 运行时数据）不再有配套工具解析，保留归档。
- 若未来需要复检测量，重新实现时应对齐当前 src 接口（PlacementCorrectionStack 已无 placement_correction 参数，#331 口径）。
