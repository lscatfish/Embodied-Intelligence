# 小具同学 唤醒词检测 - 基于 openWakeWord

> **废弃说明（2026-08-04，issue #234）**：产品唤醒引擎已切换 sherpa-onnx KWS，本工作区仅作训练/实验参考保留，不再作为产品引擎。


## 概述

使用 [openWakeWord](https://github.com/dscripka/openWakeWord) 的音频 embedding 模型作为特征提取器，
训练分类器来检测中文唤醒词「小具同学」。

**方案选择原因**：openWakeWord 的完整合成数据训练管线仅支持英文（依赖英文 TTS + phonemizer），
中文唤醒词无法走该路径。因此采用其预训练的 melspectrogram + speech_embedding 模型提取 96 维音频特征，
再用真实录音 + 数据增强训练分类器。

**支持的分类器**：
- SGDClassifier（sklearn 线性，轻量 ~50KB）
- MLP（PyTorch 多层感知机，~200KB）
- 1D-CNN（PyTorch 一维卷积，捕捉时序结构）

## 目录结构

```
openWakeWord/
├── openWakeWord/              # git submodule -> github.com/dscripka/openWakeWord
├── models/                    # 预训练 ONNX 模型（从 GitHub Releases 下载）
│   ├── melspectrogram.onnx    # 1.1 MB
│   └── embedding_model.onnx   # 1.3 MB
├── src/                       # 核心模块（Python 包）
│   ├── models/                # 模型定义 + 预训练模型副本
│   │   ├── neural_classifier.py   # PyTorch MLP / 1D-CNN 分类器
│   │   ├── model_manager.py       # 模型版本管理
│   │   ├── melspectrogram.onnx
│   │   └── embedding_model.onnx
│   ├── detector/              # 实时检测器（VAD + 降噪 + 分类）
│   ├── augmentation/          # 高级数据增强（混响/远场/噪声混合）
│   ├── api/                   # WebSocket 服务端/客户端
│   ├── monitoring/            # 性能监控
│   └── tests/                 # 单元测试
├── scripts/                   # 可执行脚本（按功能分类）
│   ├── training/              # 训练脚本
│   │   ├── train_model.py         # SGD 基线（同根目录版本）
│   │   ├── train_neural.py        # 神经网络版（MLP / CNN1D）
│   │   ├── train_enhanced.py      # 增强版（混响+远场+噪声增强）
│   │   └── optimize_model.py      # 超参数优化
│   ├── evaluation/            # 评估脚本
│   ├── demo/                  # 实时麦克风检测 Demo（多版本）
│   └── tools/                 # 工具脚本
├── docs/                      # 补充文档
├── train_data/                # 训练数据
│   ├── *.m4a / *.mp3 / *.wav  # 正样本（含"小具同学"的录音）
│   ├── negative/              # 负样本-自有（不含唤醒词的语音）
│   ├── quiet/                 # 负样本-静音（麦克风电噪/环境底噪）
│   ├── ESC-50-master/         # 负样本-ESC（环境声音数据集）
│   ├── Mandarin_Chinese_Conversational_Speech_Corpus/
│   │   └── WAV/               # 负样本-普通话（对话语料，约 4 小时）
│   ├── wav/                   # [自动生成] 正样本 16kHz WAV 缓存
│   ├── wav_negative/          # [自动生成] 自有负样本 WAV 缓存
│   └── wav_quiet/             # [自动生成] 静音负样本 WAV 缓存
├── output/                    # 训练产物
│   ├── xiaoju_wakeword.pkl        # SGD 分类器
│   ├── xiaoju_wakeword_mlp.pkl    # MLP 分类器
│   ├── xiaoju_wakeword_cnn1d.pkl  # CNN1D 分类器
│   ├── *_metadata.json            # 各模型的最优阈值等元数据
│   ├── feature_cache/             # [自动生成] 分源特征窗口缓存
│   └── features.dat              # [自动生成] 训练用特征 memmap
├── train_model.py             # 快捷入口：SGD 训练（同 scripts/training/）
├── test_offline.py            # 快捷入口：离线验证
├── demo_realtime.py           # 快捷入口：实时麦克风检测
├── pyproject.toml             # 独立 uv 环境配置
├── AGENTS.md                  # AI 助手指南
├── STRUCTURE.md               # 详细结构说明
└── README.md                  # 本文件
```

## 快速开始

```bash
cd openWakeWord

# 1. 安装依赖（独立环境，不影响主项目）
uv sync

# 2. 训练 SGD 基线模型（最快，无需 PyTorch）
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:2:1

# 3. 训练神经网络模型（需要 PYTHONPATH）
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type mlp --reuse-cache
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type cnn1d --reuse-cache

# 4. 离线验证
uv run python test_offline.py

# 5. 实时检测 Demo（需要麦克风）
uv run python demo_realtime.py                          # SGD 模型
PYTHONPATH=. uv run python scripts/demo/demo_realtime_neural.py --model-type mlp   # MLP
PYTHONPATH=. uv run python scripts/demo/demo_realtime_neural.py --model-type cnn1d # CNN1D
```

> **注意**：`scripts/` 下的脚本通过 `from src.xxx import ...` 导入模块，
> 运行时需要 `PYTHONPATH=.`（或从 IDE 配置项目根为 source root）。
> 根目录的 `train_model.py` / `demo_realtime.py` / `test_offline.py` 是自包含的，不需要 PYTHONPATH。

## 训练数据组织

| 位置 | 类别 | 说明 |
|------|------|------|
| `train_data/` 根目录 | 正样本 | 所有含"小具同学"的录音，支持 m4a/mp3/flac/ogg/wav 任意格式 |
| `train_data/negative/` | 负样本-自有 | 不含唤醒词的语音（其他词句、日常对话等） |
| `train_data/quiet/` | 负样本-静音 | 麦克风电噪、无人声的环境底噪（提升"没声音时不误唤醒") |
| `train_data/ESC-50-master/` | 负样本-ESC | 2000 个环境声音（狗叫、雨声、键盘、引擎等），直接读取不复制 |
| `train_data/Mandarin_.../WAV/` | 负样本-普通话 | 30 条普通话对话（约 4 小时），降低日常对话误唤醒；直接读取不复制 |

**规则**：只要录音里没有"小具同学"四个字，都算负样本。

## 训练流程（流式，内存可控）

1. **格式转换**：ffmpeg 统一转为 16kHz 16bit mono WAV（已有的跳过）
2. **数据增强**（仅正样本）：时间偏移 ±100ms、变速 0.9~1.1x、加高斯噪声 SNR 20~40dB、音量扰动 0.7~1.3x；增强版额外支持混响模拟、远场模拟、噪声混合
3. **特征提取（流式落盘）**：长音频按 30 秒分段（2 秒重叠）提特征，分块写入 `output/feature_cache/`；超大源按预算提前停止；joblib 多线程并行
4. **负样本混合**：按 `--neg-mix` 权重在四源间分配，总量由 `--max-neg` 控制
5. **正样本配比**：`--pos-ratio` 控制正负比例（物理截断 + sample_weight 微调）
6. **训练**：SGD 版用 partial_fit mini-batch；神经网络版用 Adam + BCEWithLogitsLoss + 早停

## 训练参数

| 参数 | 作用 | 默认 |
|------|------|------|
| `--pos-ratio` | 正负样本比例（1.0=1:1） | 1.0 |
| `--max-neg` | 负样本窗口总数上限（0=全量） | 0 |
| `--neg-mix` | 四源比例 `自有:ESC:普通话:静音`，如 `1:2:2:1` | 无（全量混合） |
| `--n-augments` | 每条正样本增强倍数 | 5 |
| `--epochs` | 训练轮数 | SGD=3, 神经网络=20 |
| `--batch-size` | mini-batch 大小 | SGD=8192, 神经网络=256 |
| `--alpha` | SGD L2 正则（仅 SGD 版） | 1e-4 |
| `--learning-rate` | 学习率（仅神经网络版） | 1e-3 |
| `--model-type` | 模型类型（仅神经网络版）：mlp / cnn1d | mlp |
| `--reuse-cache` | 复用已提取特征，跳过转换与提取 | 关 |

```bash
# SGD 基线（推荐起步）
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:2:1

# 神经网络 MLP（复用特征缓存）
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type mlp --max-neg 60000 --neg-mix 1:2:2:1 --reuse-cache

# 神经网络 CNN1D
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type cnn1d --max-neg 60000 --neg-mix 1:2:2:1 --reuse-cache

# 增强版（混响+远场+噪声增强，需重新提取特征）
PYTHONPATH=. uv run python scripts/training/train_enhanced.py --model-type mlp --max-neg 60000 --neg-mix 1:2:2:1
```

## 模型对比（2026-08-01 实测）

| 模型 | 验证集准确率 | ROC AUC | 最优阈值 | 产物大小 |
|------|-------------|---------|----------|----------|
| SGD（线性） | 97.6% | — | — | ~50 KB |
| MLP | 99.8% | 1.0 | 0.94 | ~200 KB |
| CNN1D | 99.95% | 1.0 | 0.64 | ~100 KB |
| 增强版 MLP | 99.93% | 1.0 | 0.66 | ~200 KB |

> 注：验证集准确率基于训练数据划分，不代表真实环境表现。
> 实际场景中 Azure 唤醒词引擎仍显著优于本地方案（多说话人/多环境泛化能力差距）。

## 纯推理部署开销

| 文件 | 大小 | 用途 |
|------|------|------|
| melspectrogram.onnx | 1.1 MB | 音频 → 梅尔频谱 |
| embedding_model.onnx | 1.3 MB | 频谱 → 96 维向量 |
| xiaoju_wakeword*.pkl | 50~200 KB | 分类器 |
| **合计** | **~2.5 MB** | |

- SGD 版运行时依赖：onnxruntime（CPU）+ numpy + scipy + scikit-learn
- 神经网络版额外需要：torch（推理）
- 每 80ms 处理一个 1280 样本音频块，单次推理 < 1ms（CPU），内存 ~50MB

## 技术细节

1. **特征提取**：音频 → melspectrogram (76帧x32) → speech_embedding (96维)，与 openWakeWord 推理管线一致
2. **分类器输入**：16 帧 embedding 拼接（1536 维），约 1.28 秒上下文
3. **实时检测**：每 80ms 处理一个音频块，滑窗更新 embedding 缓冲区，达到 16 帧时做预测
4. **冷却机制**：检测到唤醒词后 2 秒内不重复触发
5. **VAD 前置**（增强检测器）：Silero VAD 判断有无人声，静音段跳过推理
6. **噪声抑制**（增强检测器）：自适应维纳滤波，利用 VAD 静音段更新噪声估计

## 与主项目的关系

本目录完全独立于 `src/embodied_agent/`（独立 uv 环境、独立 Python 版本）。
主项目通过 `speech/engines/oww_wakeup.py` 只读引用本目录的模型文件：
- ONNX 模型：`models/melspectrogram.onnx` + `models/embedding_model.onnx`
- 分类器：`output/xiaoju_wakeword.pkl`

主项目默认唤醒引擎是 Azure（`wakeup_engine = "azure"`），OWW 需显式配置启用。

## 环境说明

- Python >=3.10（独立 venv，不影响主项目）
- onnxruntime（CPU，embedding 推理）
- PyTorch >=2.0（神经网络训练/推理）
- 清华 PyPI 镜像（pyproject.toml 已配置）

## 已完成优化

- [x] 数据增强（变速、加噪、时间偏移、音量扰动）
- [x] ESC-50 环境声音数据集作为负样本
- [x] 静音（麦克风电噪）作为独立负样本源
- [x] 普通话对话语料作为独立负样本源
- [x] 四源负样本比例 + 训练量可配（--neg-mix / --max-neg / --pos-ratio）
- [x] 流式训练（特征落盘 + memmap + partial_fit，内存可控）
- [x] joblib 多线程并行特征提取
- [x] MLP / 1D-CNN 神经网络分类器（scripts/training/train_neural.py）
- [x] 高级数据增强：混响模拟、远场模拟、噪声混合（scripts/training/train_enhanced.py）
- [x] VAD 前置检测（src/detector/vad_processor.py，Silero VAD）
- [x] WebSocket 服务（src/api/websocket_server.py）

## 后续优化方向

- [ ] 换用 wav2vec2 / HuBERT 特征提取器（更强表达力，推理更重）
- [ ] 补充多说话人正样本（当前仅 1~2 人，泛化不足）
- [ ] 安装 pyroomacoustics 启用真实混响模拟（当前缺失，增强版回退为无混响）
- [ ] 集成到 EAI_BOX 部署包（WebSocket 对接）
