# 2026-09-01 删除 vision 词典 `__init__.py` 幽灵条目（issue #1128）

## 变更

- `tests/embodied_agent/vision/AGENTS.md` 文件词典删除 `__init__.py — 测试包标记。` 一行。该文件在工作区与 git 历史中从未存在，词典只列实际存在文件的约定被恢复（与 calibration/camera/cli/data 等其它无包标记目录的体例一致）。零行为变更，纯文档修正。

## 历史核实（与 issue / 复查结论的偏差）

- **幽灵条目属实且唯一**：全 tests 树 10 份含 `__init__.py` 条目的词典中，只有 vision 一处是幽灵；9 处有真实 `__init__.py` 的目录（agent/ai/debug/deploy/e2e/gui/infra/net/speech）词典条目正确。vision 词典其余条目与 vm/ 子目录词典均无幽灵。条目源于 b451f2fb（2026-08-29 一次性补齐 23 份词典）照抄模板漏改。
- **复查对原票的两处纠正均属实**：tests 树确实有 9 个 `__init__.py`（原票称「全无」有误）；「加包标记后 importmode basedir 上移破坏裸 import」的推论虽基于错误前提，但结论方向成立——本票同样判定**不可**补 `__init__.py`：pytest prepend importmode 下，vision 补包标记会把 basedir 从 `vision/` 上移到 `embodied_agent/`，测试模块名变为 `embodied_agent.vision.test_*`，打断 vision 依赖的跨目录裸 import（`from camera_model_testkit import ...` / `from pool_cache import ...`）。
- **修复取「删除行」而非「加显式说明」**：在 vision 单独加「本目录无 `__init__.py`」说明会造成与其余 5 个非包目录（calibration/camera/cli/data 等）的新不对称；删除幽灵行即恢复既有不变式，最小且一致。

## 测试

- 纯文档改动，`src/` 与测试代码零改动；无需跑测试。`uv run ruff` 不受影响。

## 遗留

- 无。若未来想在 tests/AGENTS.md 层统一说明「非包目录 + sys.path 注入」的解析机制，属独立议题，不在本票范围。
