# 2026-09-02 issue#1015：KWS 测试 docstring 样本数去硬编码

## 变更

`tests/embodied_agent/speech/test_kws_wakeup.py` 的 docstring 硬编码了已过期的样本数
（写「2 正 + 9 负」，数据集经历史负样本清理后实际为 **2 正 + 3 负**：`wav/` 2 个正样本 +
`wav_negative/` 2 个干扰负样本 + `wav_quiet/` 1 个安静负样本）。

按 issue 建议的「更稳」方案（不硬编码样本数，词典侧既有惯例），三处 docstring 统一改为
以仓库现有数据集为准：

- 模块 docstring：「wav 样本（2 正 + 9 负）」→「（正/负样本数以仓库现有数据集为准）」
- `positive_samples` fixture：「2 个正样本」→「仓库现有正样本」
- `negative_samples` fixture：「9 个干净负样本」→「仓库现有干净负样本」

## 测试

- `uv run ruff check` / `ruff format --check`：通过
- `uv run pytest tests/embodied_agent/speech/test_kws_wakeup.py -q`：5 passed, 10 skipped
  （跳过为依赖真实 KWS 模型用例，本机未下载模型，守卫预期行为）

## 说明

- 第 271 行注释「spike 阈值扫描：0.9 下正样本 0/11」为 issue #234 时期的阈值扫描结果记录，
  非数据集样本数，不在本次范围内。
- 行为断言 `assert len(positive_samples) == 2` 属测试与数据同生共死的锁定，保持不变。

## 下一步

- PR 合入 building 后关闭 issue #1015。
