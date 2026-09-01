# 2026-09-02 KWS 唤醒测试守卫粒度收窄（issue #1139）

## 背景与核实

issue #1139（building 侧扫描存疑票）经代码独立核实：**属实**。`tests/embodied_agent/speech/test_kws_wakeup.py` 模块级 `pytestmark = skipif(模型文件不存在)`（守卫条件调 `kws_model_files()[0]`，检查 `kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/` 首文件）。模型目录 gitignore（`.gitignore:305` `kws/sherpa-onnx-*/`），CI fresh checkout 无模型 → 守卫恒真 → **模块内全部 14 用例 skipped**，包括不触碰模型文件的纯逻辑契约用例：

- `kws_model_files("fp32"/"int8")` 文件名拼接契约（encoder/decoder/joiner 前缀、`.int8.onnx` 后缀）
- `kws_model_files("fp16")` 抛 `ValueError`
- `kws_required_files` 结构（tokens 尾 + int8 四件套）
- 空目录构造 `KwsWakeWord` 抛 `FileNotFoundError`（仅依赖 sherpa_onnx，speech extra）
- 工厂 unsupported engine 抛 `ValueError`

这组函数是 speech/AGENTS.md 明载的「KWS 配置与模型单一来源」（pc_service /health、gui 就绪检查、model_sync 清单、kws 评估脚本、speech_dist 铺平拷贝均消费），tests/ 下仅本文件命中——模块级 skip 使其在 CI 零覆盖，违反 tests/AGENTS.md 纪律 3（纯逻辑单测不应被现场资源守卫连带跳过）。

## 变更

- `tests/embodied_agent/speech/test_kws_wakeup.py`：
  - 移除模块级 `pytestmark`；改 `KWS_MODEL_AVAILABLE` 标志 + `_MODEL_SKIP` 标记。
  - 真需模型的用例逐个/按类打 `@_MODEL_SKIP`：`test_int8_precision_engine_loads`、`test_is_wakeword_engine`、`test_silence_does_not_trigger`、`test_factory_kws`；`TestKwsDetection` 整类 `pytestmark = _MODEL_SKIP`（全为真样本检测）。
  - 拆分 `test_required_files_and_ready`：纯逻辑 `test_required_files_structure` 无条件跑，需模型目录的 `test_model_ready_check` 打 skip。
  - 纯逻辑用例（`test_fp32_and_int8_names` / `test_invalid_precision_raises` / `test_model_missing_raises` / `test_unsupported_engine_raises` / `test_required_files_structure`）无条件跑。
- `tests/embodied_agent/speech/AGENTS.md`：同步 test_kws_wakeup.py 条目（守卫收窄到真需模型用例）。

生产代码零改动。

## 测试结果

- 模型缺失环境（worktree，等同 CI）：`uv run pytest tests/embodied_agent/speech/test_kws_wakeup.py -v` → **5 passed（纯逻辑契约全跑）+ 10 skipped（模型依赖）**，此前为 14 skipped。
- `uv run ruff format --check` + `uv run ruff check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：全部通过。
- CI 等效门禁 `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：全绿（CI 关闭，本地兜底）。

## 遗留

- 无。模型文件在位环境的完整行为（`test_model_ready_check` 断言 `kws_model_ready(...) is True`）依赖真模型，由有模型机器验证；CI/无模型机器按 skip 兜底。
