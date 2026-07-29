# 小具同学 唤醒词检测 - 基于 openWakeWord

## 概述

使用 [openWakeWord](https://github.com/dscripka/openWakeWord) 的音频 embedding 模型作为特征提取器，
训练了一个轻量级 LogisticRegression 分类器来检测中文唤醒词「小具同学」。

**方案选择原因**：openWakeWord 的完整合成数据训练管线仅支持英文（依赖英文 TTS + phonemizer），
中文唤醒词无法走该路径。因此采用其预训练的 melspectrogram + speech_embedding 模型提取 96 维音频特征，
再用真实录音 + 数据增强训练分类器。

## 目录结构

```
openWakeWord/
├── openWakeWord/              # git submodule -> github.com/dscripka/openWakeWord
├── models/                    # 预训练 ONNX 模型（从 GitHub Releases 下载）
│   ├── melspectrogram.onnx    # 1.1 MB
│   └── embedding_model.onnx   # 1.3 MB
├── train_data/
│   ├── *.m4a / *.wav          # 正样本（含"小具同学"的录音）
│   ├── negative/              # 负样本（不含唤醒词的语音）
│   ├── ESC-50-master/         # ESC-50 环境声音数据集（负样本，不复制，直接读取）
│   ├── wav/                   # [自动生成] 正样本 16kHz WAV 缓存
│   └── wav_negative/          # [自动生成] 负样本 16kHz WAV 缓存
├── output/
│   └── xiaoju_wakeword.pkl    # 训练好的分类器模型 (50 KB)
├── train_model.py             # 训练脚本（自动转换 + 增强 + 并行提取 + 训练）
├── test_offline.py            # 离线验证脚本
├── demo_realtime.py           # 实时麦克风检测 Demo
├── pyproject.toml             # 独立 uv 环境配置
└── README.md                  # 本文件
```

## 快速开始

```bash
cd openWakeWord

# 1. 安装依赖（独立环境，不影响主项目）
uv sync

# 2. 训练模型（全自动：格式转换 → 数据增强 → 并行特征提取 → 训练）
uv run python train_model.py

# 3. 离线验证
uv run python test_offline.py

# 4. 实时检测 Demo（需要麦克风）
uv run python demo_realtime.py
uv run python demo_realtime.py --threshold 0.5   # 调低阈值
uv run python demo_realtime.py --list-devices     # 查看音频设备
```

## 训练数据组织

| 位置 | 类别 | 说明 |
|------|------|------|
| `train_data/` 根目录 | 正样本 | 所有含"小具同学"的录音，支持 m4a/mp3/flac/ogg/wav 任意格式 |
| `train_data/negative/` | 负样本 | 不含唤醒词的语音（其他词句、日常对话等） |
| `train_data/ESC-50-master/` | 负样本 | 2000 个环境声音（狗叫、雨声、键盘、引擎等），直接从原目录读取不复制 |

**规则**：只要录音里没有"小具同学"四个字，都算负样本。

## 训练流程

1. **格式转换**：自动检测所有音频文件，ffmpeg 统一转为 16kHz 16bit mono WAV
2. **数据增强**（仅正样本）：时间偏移 ±100ms、变速 0.9~1.1x、加高斯噪声 SNR 20~40dB、音量扰动 0.7~1.3x，每条原始录音生成 5 个增强版本
3. **特征提取**：joblib 多线程并行（threading 后端），tqdm 显示进度
4. **样本平衡**：正样本过采样（重复）至与负样本数量一致
5. **训练**：StandardScaler + LogisticRegression (C=0.01)，5 折交叉验证

## 纯推理部署开销

| 文件 | 大小 | 用途 |
|------|------|------|
| melspectrogram.onnx | 1.1 MB | 音频 → 梅尔频谱 |
| embedding_model.onnx | 1.3 MB | 频谱 → 96 维向量 |
| xiaoju_wakeword.pkl | 50 KB | LogisticRegression 分类器 |
| **合计** | **~2.5 MB** | |

- 运行时依赖：onnxruntime（CPU）+ numpy + scipy + scikit-learn
- 无需 GPU，无需 PyTorch/TensorFlow
- 每 80ms 处理一个 1280 样本音频块，单次推理 < 1ms（CPU），内存 ~50MB
- 比 Azure SDK 轻一个数量级，不存在会话阻塞问题

## 技术细节

1. **特征提取**：音频 → melspectrogram (76帧x32) → speech_embedding (96维)，与 openWakeWord 推理管线一致
2. **分类器**：StandardScaler + LogisticRegression (C=0.01)，输入为 16 帧 embedding 拼接（1536 维）
3. **实时检测**：每 80ms 处理一个音频块，滑窗更新 embedding 缓冲区，达到 16 帧时做预测
4. **冷却机制**：检测到唤醒词后 2 秒内不重复触发

## 与主项目的关系

本 Demo 完全独立于 `src/embodied_agent/`，不修改任何主项目代码。
若验证效果满意，后续可将 `EmbeddingExtractor` + 分类器封装为 `SpeechPC` 的唤醒词服务替换 Azure `.table` 方案，
接口保持不变（仅替换内部唤醒检测逻辑）。

## 环境说明

- Python 3.12（独立 venv，不影响主项目的 3.10 环境）
- onnxruntime 1.28（CPU，仅用于 embedding 推理）
- 未安装/修改主项目的 onnxruntime-gpu、sherpa-onnx 等

## 后续优化方向

- [x] 数据增强（变速、加噪、时间偏移、音量扰动）
- [x] ESC-50 环境声音数据集作为负样本
- [x] 正样本过采样平衡
- [x] joblib 多线程并行特征提取
- [ ] 尝试小型 MLP / 1D-CNN 替代 LogisticRegression（捕捉时序结构）
- [ ] 换用 wav2vec2 / HuBERT 特征提取器（更强表达力，推理更重）
- [ ] 集成 VAD（静音检测）减少无效推理
- [ ] 封装为 WebSocket 服务对接 EAI_BOX
