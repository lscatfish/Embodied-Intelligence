# kws/ — sherpa-onnx KWS 唤醒词工程

本项目使用 sherpa-onnx 的 zipformer KWS 模型做本地唤醒词（"小具同学"）识别，替代已废弃的 openWakeWord（issue #234/#248）。

## 模型获取（不入库）

模型文件约数十 MB，不入库。从 ModelScope 克隆（Apache-2.0，与模型自带 README 一致）：

```bash
git lfs install
git clone https://www.modelscope.cn/pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.git kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01
```

模型目录按 `kws/sherpa-onnx-*/` 规则被 gitignore。就绪后 `tests/embodied_agent/speech/test_kws_wakeup.py` 自动执行真实样本回归。

## 测试样本（已入库）

- `tests/embodied_agent/data/kws_samples/` 为精剪后的评测样本：2 个正样本（"小具同学"）+ 1 个静音 + 2 个负样本，共 5 个。
- 原始 `kws/train_data/`（含误标注的 `录音 (34)/(60).wav` 等）被 gitignore，不入库。

## 配套工具

- `spike_eval.py` / `threshold_sweep.py`：阈值扫描与误触发评估脚本。
- `demo_realtime.py`：实时唤醒演示。
