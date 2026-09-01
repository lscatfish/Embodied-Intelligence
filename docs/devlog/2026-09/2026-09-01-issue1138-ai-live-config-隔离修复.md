# 2026-09-01 live 冒烟配置移入 fixture 隔离后构造（issue #1138）

## 变更

- `tests/embodied_agent/ai/test_ai_live.py`：
  - 删除模块级 `_CONFIG = AppConfig()`（pytest 收集期 import 时执行，早于 autouse `_isolate_dotenv_env`，会吞进 OS 残留 `AI_BASE_URL` 等）。
  - 在 `ai` fixture 内构造 `config = AppConfig()`（autouse 隔离先于显式 fixture setup，构造时只吃 .env + 默认值），并注明 live 冒烟有意消费 .env 的真实 LM Studio 地址、勿改 `_env_file=None`（会落到内置默认 198.18.0.1:1234，破坏 live 语义）。
- 只改测试，`src/` 零改动；`_CONFIG` 仅被 `ai` fixture 消费（无收集期 skipif/parametrize 依赖），移入 fixture 无功能损失。

## 历史核实（issue 分析成立）

- 原始设计（8233f756）：模块级 `_CONFIG` 由探测 `_lm_studio_up()` 与 `ai` fixture 共用，本意同源。
- ADR 0016（74e1e87c）把 LM Studio 探测惰性化并入 conftest 共享 fixture 后，探测端改为执行期在函数内 `AppConfig()`（隔离后构造，只吃 .env），而 `test_ai_live.py` 的 `_CONFIG` 仍停在 import 期——「探测与用例不同源」正是这次迁移引入的。
- 修复后两处都在 autouse 隔离之后构造、读取相同输入（.env + 默认值），恢复同源语义。
- issue 的修法方向（移入 fixture、禁止 `_env_file=None`）与仓库测试纪律（`tests/AGENTS.md` 隔离/同源）一致，全仓仅此一处模块级裸 `AppConfig()`，就地修即可，无需过度设计。

## 测试

- `uv run ruff check` / `ruff format --check`：通过。
- `tests/embodied_agent/ai/test_ai_live.py`：5 skipped（本机 LM Studio 离线，符合预期）。
- `tests/embodied_agent/ai/` 全量：32 passed, 5 skipped。

## 遗留

- 无。
