# openWakeWord/ 模块指南

本目录是第三方唤醒词库 [openWakeWord](https://github.com/dscripka/openWakeWord) 的本地
vendored 副本 + 「小具同学」唤醒词训练工作区，**不是本项目源码**（独立 uv 环境，
pyproject 项目名 `oww-xiaoju-demo`）。其中 `openWakeWord/openWakeWord/` 是官方仓库的
git submodule。

## 目录结构速查

| 目录/文件 | 作用 |
|-----------|------|
| `models/` | 预训练 ONNX 模型（melspectrogram + embedding，冻结不训练） |
| `src/` | 核心 Python 包：检测器、VAD、降噪、WebSocket API、神经网络分类器、数据增强、监控 |
| `src/models/` | PyTorch MLP/CNN1D 分类器定义 + ONNX 模型副本 |
| `scripts/training/` | 训练脚本（SGD 基线 / 神经网络 / 增强版） |
| `scripts/demo/` | 实时麦克风检测 Demo（多版本：基础/VAD/神经网络/增强/监控） |
| `scripts/evaluation/` | 离线评估脚本 |
| `train_data/` | 训练语料（正样本 + 四源负样本），已 gitignore |
| `output/` | 训练产物（.pkl 模型 + 特征缓存），已 gitignore |
| `train_model.py` | 快捷入口：SGD 训练（自包含，无需 PYTHONPATH） |
| `demo_realtime.py` | 快捷入口：实时检测（自包含） |
| `test_offline.py` | 快捷入口：离线验证（自包含） |

## 项目实际使用方式

主项目把它当作**可选唤醒词引擎**（`src/embodied_agent/speech/engines/oww_wakeup.py`）：

- 默认读取本目录 `models/` 下的预训练 ONNX 模型
  （`melspectrogram.onnx` + `embedding_model.onnx`，见 `speech/config.py` 的 `oww_model_dir` 默认值）；
- 分类器模型默认取 `output/xiaoju_wakeword.pkl`（`oww_classifier_path` 默认值）；
- 注意：`wakeup_engine` 默认是 `"azure"`（Azure `.table` 方案），OWW 引擎需显式配置启用。

## 训练命令

```bash
cd openWakeWord

# SGD 基线（自包含，无需 PYTHONPATH）
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:2:1

# 神经网络版（需要 PYTHONPATH=. 才能 import src.*）
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type mlp --reuse-cache
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type cnn1d --reuse-cache

# 增强版（混响+远场+噪声增强，需重新提取特征）
PYTHONPATH=. uv run python scripts/training/train_enhanced.py --model-type mlp
```

## 注意事项

- **不要修改此目录**：它是训练/参考工作区，改动不影响主项目运行时行为（主项目只读模型文件）。
- 模型文件在 `models/`（预训练 embedding）和 `output/`（训练产物），训练语料在 `train_data/`。
- `scripts/` 下的脚本依赖 `from src.xxx import ...`，运行时必须设置 `PYTHONPATH=.`。
  根目录的 `train_model.py` / `demo_realtime.py` / `test_offline.py` 是自包含的，不需要。
- 训练/验证/实时 Demo 的用法见本目录 [README.md](README.md)。
