# 2026-09-01 issue1130：low_saturation 打标阈值 docstring 漂移修正

## 背景

issue #1130（全仓静态扫描 T06-vision 分块）发现
`test_profile_marks_low_saturation_samples` 的 docstring 声称「S 下限 < 30 的存量样本
被打 low_saturation 标」，而生产契约实为 `< 10`（`_LOW_SAT_FLAG_THRESHOLD = 10`）。
复查子代理判定属实（低危）：测试文档与生产契约漂移。

## 历史核实

- `_LOW_SAT_FLAG_THRESHOLD = 10` 自 c45e130c（2026-07-29「每样本独立面积窗口 + 采样护栏」）
  引入即带拍板注释：「阈值给 10 而非 30：暗色托盘样本量化下限本就二十几（含边距），
  S 下限≈0 才是真框错」；生产契约从未是 30。
- 同一提交写入的测试 docstring 却写成「< 30」，漂移至今；三断言样本（S 下限 100 / 0 / 24）
  与生产 10 阈值始终一致，非假绿。
- 若真把生产阈值改回 30，样本 3（S 下限 24）会打标，`assert samples[2]["flags"] == []`
  立即变红——即「按 docstring 对齐到 30」会被测试自身兜住，非静默误标。

## 变更

- `tests/embodied_agent/vision/test_color_calib_api.py`：
  - docstring「S 下限 < 30」→「S 下限 < 10」，与生产契约一致
  - 行注释「S 下限 24~26 … 不应被标记」补明「高于阈值 10」
  - 增补第 4 个 S 下限 8~9 的应打标样本，恢复「10 与二十几」之间区分力，
    使测试语义与 docstring 完全对齐（阈值在 (0,24] 内漂移不再静默放行）

不改生产代码。

## 验证

- `test_color_calib_api.py` 8 个测试全部通过（含修改目标 `test_profile_marks_low_saturation_samples`）。
- `ruff format` / `ruff check` 通过。

## 遗留

无。
