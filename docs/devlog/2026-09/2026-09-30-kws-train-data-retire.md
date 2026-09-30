# 2026-09-30 KWS train_data 退役

## 变更点

- 删除本地未入库目录 `kws/train_data/`（467M）：外部对话语料 `Mandarin_Chinese_Conversational_Speech_Corpus/`（444M，可从公开渠道重新获取）+ 自有原始录音约 23M（m4a/mp3 与转换 wav 双份）
- 删除配套一次性评估脚本 `kws/spike_eval.py`、`kws/threshold_sweep.py`、`kws/demo_realtime.py`（数据删除后悬空成死代码，按同生共死一并退役）
- 同步文档：`kws/README.md`（删「配套工具」段、补退役说明）、根 `AGENTS.md` 速查表 `kws/` 条目、`.gitignore` 删 `kws/train_data` 死规则、`tests/embodied_agent/speech/test_kws_wakeup.py` 顶部注释

## 依据

KWS 零训练：唤醒用 ModelScope 预训练 zipformer transducer + `kws/keywords_xiaoju.txt` 关键词表（拼音 token），不存在模型训练/微调环节。train_data 实为 issue #234 选型期一次性阈值扫描/误触发评估素材，结论（threshold=0.4）已锁定在 `test_kws_wakeup.py` 真实样本回归中；精剪评测样本 5 个早已入库 `tests/embodied_agent/data/kws_samples/`。

## 测试

`uv run pytest tests/embodied_agent/speech/test_kws_wakeup.py -v` → 15 passed（3.42s，含真模型用例，本机模型在位）。留档：`docs/devlog/2026-09/test-runs/kws-train-data-retire.md`

## 遗留

无。若将来需重调阈值，素材需重新收集/录制（原始录音已不可恢复）。
