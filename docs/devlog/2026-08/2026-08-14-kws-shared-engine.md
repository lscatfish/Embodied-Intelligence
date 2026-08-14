# 2026-08-14 KWS 唤醒引擎 4 桶 module 级共享（issue #359 / 阶段 3）

## 修改文件

- `tests/speech/test_kws_wakeup.py`（唯一改动文件；生产引擎代码零改动）

## 新增/变更功能点

- 12 处真实 `KwsWakeWord` 引擎构造按参数分 4 桶收编为 module 级共享 fixture（本文件内定义，不污染 `tests/speech/conftest.py`）：
  - 桶 A（fp32 / threshold=0.4 / cooldown=20）服务 6 个默认参数用例（含 `test_factory_kws`）
  - 桶 B（threshold=0.9）、桶 C（precision=int8）、桶 D（cooldown_chunks=10）各 1 用例
  - 总加载 9 次 → 4 次（单进程）；xdist 下每 worker 至多 4 次
- 防污染：接缝复用生产已有的 `KwsWakeWord.reset()`（stream 换新 + cooldown 清零）；每个用例进入前由 function 级包裹 fixture 自动 reset，不依赖用例自觉
- wav 样本（2 正 + 9 负）读盘解码提为 module 级 fixture（`positive_samples` / `negative_samples`），各用例共享帧序列；`_feed_wav` 改为 `_feed_frames`
- 两处"构造即抛"负路径（tmp_path 无模型、引擎名非法）不走共享 fixture，保持原样；模型缺失 skip 机制保持原样
- 断言逐条不变；`test_factory_kws` 按 spec 改用桶 A 共享引擎断言 `isinstance`（引擎来源变化是 spec 明确许可的唯一改动），代价是工厂成功路径不再单独触发一次真实构造——工厂分发仍由 `test_unsupported_engine_raises` 覆盖

## 测试结果

- `uv run pytest tests/speech/test_kws_wakeup.py -v --durations=20`：14 passed（正序/反序各跑一遍均全绿，反序验证共享引擎跨用例 reset 后判定与独立引擎一致）
- `uv run pytest tests/speech -q`：91 passed, 2 skipped，speech 域无回归
- `uv run pytest tests/ -q`：1426 passed, 4 failed——4 个失败（`tests/ai/test_ai_live.py` ×2、`tests/replay/test_e2e_replay*.py` ×2）在未改造的基线分支上复跑同样失败，属既有失败，与本改动无关
- `uv run ruff check` / `ruff format --check`：通过

## 耗时对比（本机实测）

| 口径 | 改造前 | 改造后 | 降幅 |
| --- | --- | --- | --- |
| 单进程 `-n 0` 文件总耗时 | 6.02s | 3.95s | −34% |
| 单进程 `--durations` 累计 | ≈5.51s | ≈2.85s | −48% |
| 引擎加载次数（单进程） | 9 次 × ~0.6s | 4 次 × ~0.6s | −56% |
| 默认 xdist 单文件墙钟 | 3.33s | 3.29s | ≈持平 |

## 遗留问题

- 验收标准"文件总耗时下降 ≥50%"的基线前提是"6+ 测各 3~5s"，但本机实测单次引擎构造仅 ~0.6s（spec 基线数据应来自高负载/CI 环境）。在 spec 指定的 4 桶设计下，单进程耗时下限 ≈ 4 次加载（2.5s）+ 推理（0.4s）+ pytest/导入固定开销（~1.1s）≈ 4.0s，本机无法达到 50% 降幅；在 3~5s/测的环境下（加载成本占绝对主导）该设计可达 ≥50%。已在 PR 中如实附前后数据说明
- xdist load 模式把本文件用例散到不同 worker，module 级 fixture 在单文件 xdist 运行下墙钟收益不明显（每 worker 各自加载）；收益体现在全量套件中同 worker 多同桶用例只加载一次，以及总计算量 9→4/worker
