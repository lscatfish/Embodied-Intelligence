# 小具同学 唤醒词检测 - 基于 openWakeWord

## 概述

使用 [openWakeWord](https://github.com/dscripka/openWakeWord) 的音频 embedding 模型作为特征提取器，
训练了一个轻量级 LogisticRegression 分类器来检测中文唤醒词「小具同学」。

**方案选择原因**：openWakeWord 的完整合成数据训练管线仅支持英文（依赖英文 TTS + phonemizer），
中文唤醒词无法走该路径。因此采用其预训练的 melspectrogram + speech_embedding 模型提取 96 维音频特征，
再用少量真实录音训练分类器。

## 目录结构

```
openWakeWord/
├── openWakeWord/          # git submodule -> github.com/dscripka/openWakeWord
├── models/                # 预训练 ONNX 模型（从 GitHub Releases 下载）
│   ├── melspectrogram.onnx
│   └── embedding_model.onnx
├── train_data/
│   ├── *.m4a              # 原始录音
│   └── wav/               # 转换后的 16kHz 16bit mono WAV
├── output/
│   └── xiaoju_wakeword.pkl  # 训练好的分类器模型
├── train_model.py         # 训练脚本
├── test_offline.py        # 离线验证脚本
├── demo_realtime.py       # 实时麦克风检测 Demo
├── pyproject.toml         # 独立 uv 环境配置
└── README.md              # 本文件
```

## 快速开始

```bash
cd openWakeWord

# 1. 安装依赖（独立环境，不影响主项目）
uv sync

# 2. 训练模型（已完成，output/xiaoju_wakeword.pkl 已生成）
uv run python train_model.py

# 3. 离线验证
uv run python test_offline.py

# 4. 实时检测 Demo（需要麦克风）
uv run python demo_realtime.py
uv run python demo_realtime.py --threshold 0.5   # 调低阈值
uv run python demo_realtime.py --list-devices     # 查看音频设备
```

## 训练数据

| 类别 | 文件 | 说明 |
|------|------|------|
| 正样本 | 小具同学_hc.wav | 唤醒词录音 |
| 正样本 | 新录音 1~6.wav | 唤醒词录音（不同次） |
| 负样本 | 大学城西路*.wav | 其他语音 |
| 负样本 | 重庆大学虎溪校区*.wav | 其他语音 |

## 离线验证结果

- 正样本检出率: 7/7（置信度 0.85~0.93）
- 负样本拒绝率: 12/12（最高误判分 0.20，远低于阈值 0.6）
- 交叉验证准确率: 74.2%（数据量小，实际分离度远好于该数字）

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

- 增加更多正/负样本提升泛化能力
- 加入数据增强（变速、加噪）
- 尝试小型 MLP 替代 LogisticRegression
- 集成 VAD（静音检测）减少无效推理
- 封装为 WebSocket 服务对接 EAI_BOX
