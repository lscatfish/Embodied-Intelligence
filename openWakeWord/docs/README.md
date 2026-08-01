# 小具同学 唤醒词检测 - 基于 openWakeWord

## 概述

使用 [openWakeWord](https://github.com/dscripka/openWakeWord) 的音频 embedding 模型作为特征提取器，
训练了一个轻量级 SGDClassifier(log_loss) 分类器来检测中文唤醒词「小具同学」。

**方案选择原因**：openWakeWord 的完整合成数据训练管线仅支持英文（依赖英文 TTS + phonemizer），
中文唤醒词无法走该路径。因此采用其预训练的 melspectrogram + speech_embedding 模型提取 96 维音频特征，
再用真实录音 + 数据增强训练分类器。

## 目录结构

```
openWakeWord/
├── openWakeWord/              # git submodule -> github.com/dscripka/openWakeWord
├── scripts/                   # 可执行脚本
│   ├── training/              # 训练脚本
│   │   ├── train_model.py     # SGD 基线模型训练
│   │   ├── train_neural.py    # 神经网络模型训练 (MLP/CNN)
│   │   ├── train_enhanced.py  # 增强版训练（混响+远场+噪声）
│   │   └── optimize_model.py  # 超参数优化
│   ├── evaluation/            # 评估脚本
│   │   ├── evaluate_model.py  # 单模型评估
│   │   ├── generate_evaluation_report.py  # 综合评估报告
│   │   └── test_offline.py    # 离线验证
│   ├── demo/                  # 实时演示
│   │   ├── demo_realtime.py   # 基础实时检测
│   │   ├── demo_realtime_vad.py  # VAD 增强版
│   │   ├── demo_realtime_neural.py  # 神经网络版
│   │   ├── demo_realtime_enhanced.py  # 完整增强版
│   │   └── demo_realtime_monitored.py  # 带监控版
│   └── tools/                 # 工具脚本
│       ├── manage_models.py   # 模型版本管理
│       ├── quick_start.py     # 交互式快速启动
│       └── run_tests.py       # 测试运行器
├── src/                       # 核心模块
│   ├── api/                   # WebSocket API
│   ├── augmentation/          # 数据增强（混响、远场、噪声）
│   ├── detector/              # 唤醒词检测器
│   ├── models/                # 模型定义 + 预训练 ONNX
│   │   ├── melspectrogram.onnx    # 1.1 MB
│   │   └── embedding_model.onnx   # 1.3 MB
│   ├── monitoring/            # 性能监控
│   └── tests/                 # 单元测试
├── docs/                      # 文档
│   ├── README.md              # 本文件
│   ├── NEURAL_MODEL_GUIDE.md  # 神经网络模型指南
│   └── OPTIMIZATION_GUIDE.md  # 优化方案文档
├── train_data/                # 训练语料
│   ├── *.m4a / *.wav          # 正样本（含"小具同学"的录音）
│   ├── negative/              # 负样本-自有（不含唤醒词的语音）
│   ├── quiet/                 # 负样本-静音（麦克风电噪/无人声环境底噪）
│   ├── ESC-50-master/         # 负样本-ESC（环境声音数据集）
│   ├── Mandarin_Chinese_Conversational_Speech_Corpus/
│   │   └── WAV/               # 负样本-普通话（对话语料）
│   ├── wav/                   # [自动生成] 正样本 16kHz WAV 缓存
│   ├── wav_negative/          # [自动生成] 自有负样本 16kHz WAV 缓存
│   └── wav_quiet/             # [自动生成] 静音负样本 16kHz WAV 缓存
├── output/                    # 训练产物
│   ├── xiaoju_wakeword.pkl    # 训练好的分类器模型 (50 KB)
│   ├── feature_cache/         # [自动生成] 分源特征窗口缓存
│   └── features.dat           # [自动生成] 训练用特征 memmap
├── pyproject.toml             # 独立 uv 环境配置
└── AGENTS.md                  # AI 助手指南
```

## 快速开始

```bash
cd openWakeWord

# 1. 安装依赖（独立环境，不影响主项目）
uv sync

# 2. 训练模型（全自动：格式转换 → 数据增强 → 并行特征提取 → 训练）
uv run python scripts/training/train_model.py

# 3. 离线验证
uv run python scripts/evaluation/test_offline.py

# 4. 实时检测 Demo（需要麦克风）
uv run python scripts/demo/demo_realtime.py
uv run python scripts/demo/demo_realtime.py --threshold 0.5   # 调低阈值
uv run python scripts/demo/demo_realtime.py --list-devices     # 查看音频设备

# 5. 交互式快速启动（推荐新手）
uv run python scripts/tools/quick_start.py
```

## 训练数据组织

| 位置 | 类别 | 说明 |
|------|------|------|
| `train_data/` 根目录 | 正样本 | 所有含"小具同学"的录音，支持 m4a/mp3/flac/ogg/wav 任意格式 |
| `train_data/negative/` | 负样本-自有 | 不含唤醒词的语音（其他词句、日常对话等） |
| `train_data/quiet/` | 负样本-静音 | 麦克风电噪、无人声的环境底噪（提升"没声音时不误唤醒") |
| `train_data/ESC-50-master/` | 负样本-ESC | 2000 个环境声音（狗叫、雨声、键盘、引擎等），直接从原目录读取不复制 |
| `train_data/Mandarin_Chinese_Conversational_Speech_Corpus/WAV/` | 负样本-普通话 | 30 条普通话对话（单条 5~9 分钟，约 4 小时），提升"日常中文对话不误唤醒"；直接从原目录读取不复制 |

**规则**：只要录音里没有"小具同学"四个字，都算负样本。

## 训练流程（流式，内存可控）

1. **格式转换**：自动检测所有音频文件，ffmpeg 统一转为 16kHz 16bit mono WAV
2. **数据增强**（仅正样本）：时间偏移 ±100ms、变速 0.9~1.1x、加高斯噪声 SNR 20~40dB、音量扰动 0.7~1.3x，每条原始录音生成 5 个增强版本；负样本（自有/ESC/普通话/静音）均不增强
3. **特征提取（流式落盘）**：长音频按 30 秒分段（2 秒重叠）提特征，分块写入 `output/feature_cache/`，全程不在内存堆积全量特征；超大源（ESC-50/普通话）按 `--max-neg` 预算提前停止；四源负样本 joblib 多线程并行提取
4. **负样本混合**：按 `--neg-mix` 权重在 自有/ESC/普通话/静音 四源间分配（不够则有放回过采样，超出则随机降采样），总量由 `--max-neg` 控制；选取的窗口逐块拷贝进 `output/features.dat` memmap，同时增量拟合 StandardScaler
5. **正样本配比**：`--pos-ratio` 通过 sample_weight 实现（不物理复制），正样本总权重 = pos_ratio × 负样本总权重
6. **训练（边加载边训练）**：SGDClassifier(log_loss).partial_fit 按 mini-batch 从 memmap 随机取数，多轮 epoch，逐轮报告 5% held-out 验证集准确率

## 训练参数（控制训练量与配比）

| 参数 | 作用 | 默认 |
|------|------|------|
| `--pos-ratio` | 正样本总权重与负样本的目标比例（1.0=1:1 平衡，sample_weight 实现） | 1.0 |
| `--max-neg` | 负样本窗口总数上限（0=不限制，全量） | 0 |
| `--neg-mix` | 四源负样本比例 `自有:ESC:普通话:静音`，如 `1:2:2:1`；缺省则四源全量混合 | 无 |
| `--n-augments` | 每条正样本的数据增强倍数 | 5 |
| `--epochs` | 流式训练轮数 | 3 |
| `--batch-size` | mini-batch 窗口数 | 8192 |
| `--alpha` | SGD L2 正则强度 | 1e-4 |
| `--reuse-cache` | 复用 `output/feature_cache/` 已提取特征，跳过转换与提取（调参用；数据变更后勿用） | 关 |

```bash
# 负样本总量 60000，四源 1:2:2:1，正负权重 1:1（推荐起步配置）
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:2:1

# 拉高静音与普通话比例（更不易误唤醒），正样本权重占负样本 0.8
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:3:2 --pos-ratio 0.8

# 调参迭代：复用特征缓存，只重跑混合与训练
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:2:1 --reuse-cache --epochs 5 --alpha 5e-5
```

## 纯推理部署开销

| 文件 | 大小 | 用途 |
|------|------|------|
| melspectrogram.onnx | 1.1 MB | 音频 → 梅尔频谱 |
| embedding_model.onnx | 1.3 MB | 频谱 → 96 维向量 |
| xiaoju_wakeword.pkl | 50 KB | SGDClassifier(log_loss) 分类器 |
| **合计** | **~2.5 MB** | |

- 运行时依赖：onnxruntime（CPU）+ numpy + scipy + scikit-learn
- 无需 GPU，无需 PyTorch/TensorFlow
- 每 80ms 处理一个 1280 样本音频块，单次推理 < 1ms（CPU），内存 ~50MB
- 比 Azure SDK 轻一个数量级，不存在会话阻塞问题

## 技术细节

1. **特征提取**：音频 → melspectrogram (76帧x32) → speech_embedding (96维)，与 openWakeWord 推理管线一致
2. **分类器**：StandardScaler + SGDClassifier(log_loss, alpha=1e-4)，输入为 16 帧 embedding 拼接（1536 维）；partial_fit 增量训练，产物仍是可 predict_proba 的 sklearn Pipeline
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
- [x] 静音（麦克风电噪）作为独立负样本源
- [x] 普通话对话语料作为独立负样本源（降低日常中文对话误唤醒）
- [x] 四源负样本比例 + 训练量可配（--neg-mix / --max-neg / --pos-ratio）
- [x] 流式训练（特征落盘 + memmap + partial_fit，内存可控）
- [x] joblib 多线程并行特征提取
- [x] 尝试小型 MLP / 1D-CNN 替代线性分类器（捕捉时序结构）✨ **已完成**
- [x] 集成 VAD（静音检测）减少无效推理 ✨ **已完成**
- [x] 集成噪声抑制（Speex DSP）提升嘈杂环境表现 ✨ **已完成**
- [x] 高级数据增强（混响模拟、远场模拟、噪声混合）✨ **已完成**
- [x] 完善评估体系（FAR/FRR 曲线、ROC 分析、EER 计算）✨ **已完成**
- [x] 模型版本管理和元数据记录 ✨ **已完成**
- [x] 封装为 WebSocket 服务对接 EAI_BOX ✨ **已完成**
- [x] 性能监控和日志系统 ✨ **已完成**
- [x] 自动化测试和集成测试 ✨ **已完成**
- [ ] 换用 wav2vec2 / HuBERT 特征提取器（更强表达力，推理更重）
- [ ] 模型量化和优化（减少模型大小和推理时间）
- [ ] 多麦克风阵列支持（如硬件允许）

## 新增功能文档

- [神经网络模型使用指南](NEURAL_MODEL_GUIDE.md) - 详细介绍神经网络分类器的使用
- [优化指南](OPTIMIZATION_GUIDE.md) - 完整的优化方案文档

## 新增脚本

| 脚本 | 功能 |
|------|------|
| `train_neural.py` | 神经网络模型训练（MLP/1D-CNN） |
| `train_enhanced.py` | 增强版训练（混响、远场、噪声混合） |
| `demo_realtime_neural.py` | 神经网络实时检测 Demo |
| `demo_realtime_vad.py` | VAD 增强版实时检测 Demo |
| `demo_realtime_enhanced.py` | 完整增强版实时检测 Demo（VAD + 噪声抑制） |
| `demo_realtime_monitored.py` | 带性能监控的实时检测 Demo |
| `evaluate_model.py` | 模型评估（FAR/FRR、ROC、DET 曲线） |
| `generate_evaluation_report.py` | 生成综合评估报告 |
| `manage_models.py` | 模型版本管理工具 |
| `optimize_model.py` | 模型优化和调参工具 |
| `run_tests.py` | 运行自动化测试 |
| `api/websocket_server.py` | WebSocket 服务器 |
| `api/websocket_client.py` | WebSocket 客户端示例 |

## 新增模块

| 模块 | 功能 |
|------|------|
| `models/neural_classifier.py` | PyTorch 神经网络分类器（MLP/1D-CNN） |
| `models/model_manager.py` | 模型版本管理器 |
| `detector/vad_processor.py` | VAD 处理器（Silero VAD） |
| `detector/noise_suppressor.py` | 噪声抑制器 |
| `detector/enhanced_detector.py` | 增强版唤醒词检测器 |
| `augmentation/reverb_simulator.py` | 混响模拟器 |
| `augmentation/far_field_simulator.py` | 远场模拟器 |
| `augmentation/noise_mixer.py` | 噪声混合器 |
| `monitoring/performance_monitor.py` | 性能监控器 |
| `monitoring/metrics_collector.py` | 指标收集器 |
| `tests/` | 自动化测试套件 |
