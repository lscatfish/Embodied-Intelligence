# 2026-08-30 pytest xdist 并发封顶 16

## 变更

- `tests/conftest.py`：新增 `pytest_xdist_auto_num_workers` hook（firstresult + tryfirst），
  `-n auto`/`logical` 时 worker 数取 `min(CPU 核数, 16)`；xdist 的 `-n` 只认
  整数/auto/logical，pyproject 静态配置表达不了「auto 但封顶」，故走 hook。
- `pyproject.toml`：addopts 注释补充封顶说明与 hook 位置。`addopts = "-n auto --dist loadgroup"` 不变。

## 验证

- `-n auto`：16 workers（本机物理核 16，封顶前后一致）
- `-n logical`：32 逻辑核 → 封顶 16 workers（封顶路径实测生效）
- `-n 4`：4 workers（显式数字不经过 hook，不受限）
- `uv run pytest tests/robot_protocol`：15 passed
- ruff format / check 通过

## 备注

- 动机：本机 16GB 内存，满核并发出图/推理压力大；封顶防止换更多核机器时超开。
