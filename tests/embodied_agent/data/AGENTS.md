# tests/embodied_agent/data/ — 测试数据集词典

纯数据目录（无测试代码）：真机采集的回归照片与唤醒词样本，只被测试消费，勿手工改动。
数据与测试同生共死（数据集退役则消费测试同批删除），纪律见顶层 tests/AGENTS.md 核心纪律 3，此处不展开。

## 文件词典

- `issue141/` — 单张 gamma 洗白现场图（`00_20260731122432932.jpg`）：issue #141 双绿（物块 + 低饱和托盘）识别回归的输入；消费方 `vision/test_issue141_washed_colors.py`
- `kws_samples/` — sherpa-onnx KWS 唤醒词评测样本集（模型文件不入库，在仓库 `kws/`，样本入库）；消费方 `speech/test_kws_wakeup.py`（module 级共享 fixture 一次性读盘解码）
  - `wav/` — 唤醒词「小具同学」正样本录音，驱动触发用例
  - `wav_negative/` — 干扰语音负样本，锁不误触发
  - `wav_quiet/` — 安静环境负样本，与 `wav_negative/` 合并构成干净负样本池
- `pack4_task2/` — 任务二检测回归基准照片集（真机照片 + source/target 颜色档案，LFS 入库）；消费方 `vision/` 四个回归测试与 `ai/test_ai_live.py` 任务卡样例；文件级明细见 [pack4_task2/AGENTS.md](pack4_task2/AGENTS.md)

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
