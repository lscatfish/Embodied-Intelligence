# VM 冒烟服务 ruff lint/format 清理（issue #105）

日期：2026-07-31

## 背景

issue #105：`uv run ruff check src/ tests/ tools/vm_smoke_server/` 报 11 个错误（`main.py` 的 I001 import 排序 + F401 unused import），`ruff format --check` 报 3 个文件需 reformat（`control.py` / `server.py` / `tests/test_vm_smoke_server.py`）。均 pre-existing，非 #103 引入。

## 关键决策

`main.py` 的 F401 是**误报**：line 27-33 的 import（`BLOCK_POSES` / `COLORS` / `capture_image` / `format_error` 等）是**故意 re-export**，供 `tests/test_vm_smoke_server.py` 的 `from main import (...)` 使用（line 25 注释已说明）。

⚠️ **不能直接 `ruff check --fix`**：ruff 会把 `except` 块的回退 import（`from scene import ...` 等绝对 import 回退路径）误删成 `pass`，破坏 `python main.py` 直接运行时的 import 回退机制。必须手动改。

## 修改的文件

1. `tools/vm_smoke_server/main.py`
   - 加 `__all__` 列表显式声明 re-export（16 个符号），ruff 据此不报 F401，且不再误删 except 块。
   - 手动排序 try/except 内 import 块（capture / scene / server 字母序），消除 I001；except 回退块保留。

2. `tools/vm_smoke_server/control.py`、`server.py`、`tests/test_vm_smoke_server.py`
   - `ruff format` 纯格式化（行宽合并、切片冒号空格 `pool_index :]`），无逻辑改动。

## 测试结果

```powershell
uv run ruff check src/ tests/ tools/vm_smoke_server/
uv run ruff format --check src/ tests/ tools/vm_smoke_server/
uv run pytest tests/ tools/vm_smoke_server/tests/ -q
```

- ruff check：All checks passed!
- ruff format --check：166 files already formatted
- 全量测试：**712 passed, 8 skipped, 0 error**（re-export 正常，`from main import` 未受影响）

## 遗留 / 说明

- 无。issue #105 范围内问题全部解决。
