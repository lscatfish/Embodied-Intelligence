# openWakeWord/ 模块指南

本目录是第三方唤醒词库 [openWakeWord](https://github.com/dscripka/openWakeWord) 的本地
vendored 副本 + 「小具同学」唤醒词训练工作区，**不是本项目源码**（独立 uv 环境，
pyproject 项目名 `oww-xiaoju-demo`）。其中 `openWakeWord/openWakeWord/` 是官方仓库的
git submodule。

## 项目实际使用方式

主项目把它当作**可选唤醒词引擎**（`src/embodied_agent/speech/engines/oww_wakeup.py`）：

- 默认读取本目录 `models/` 下的预训练 ONNX 模型
  （`melspectrogram.onnx` + `embedding_model.onnx`，见 `speech/config.py` 的 `oww_model_dir` 默认值）；
- 分类器模型默认取 `output/xiaoju_wakeword.pkl`（`oww_classifier_path` 默认值）；
- 注意：`wakeup_engine` 默认是 `"azure"`（Azure `.table` 方案），OWW 引擎需显式配置启用。

## 注意事项

- **不要修改此目录**：它是训练/参考工作区，改动不影响主项目运行时行为（主项目只读模型文件）。
- 模型文件在 `models/`（预训练 embedding）和 `output/`（训练产物），训练语料在 `train_data/`。
- 训练/验证/实时 Demo 的用法见本目录 [README.md](README.md)（`uv sync` 后跑
  `train_model.py` / `test_offline.py` / `demo_realtime.py`，环境独立于主项目）。
