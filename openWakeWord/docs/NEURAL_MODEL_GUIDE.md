# 神经网络唤醒词模型使用指南

本文档介绍如何使用基于 PyTorch 的神经网络分类器来替代传统的 SGDClassifier，以提升「小具同学」唤醒词检测的性能。

## 概述

神经网络分类器相比传统的线性 SGDClassifier 具有以下优势：

1. **更强的表达能力**：能够捕捉特征之间的非线性关系
2. **更好的泛化能力**：在嘈杂环境和远场场景下表现更稳定
3. **可学习的特征组合**：自动学习有用的特征组合，无需人工特征工程

## 模型架构

### MLP (多层感知机)

```
输入 (1536维) → Linear(256) → ReLU → Dropout → BatchNorm
              → Linear(128) → ReLU → Dropout → BatchNorm
              → Linear(64)  → ReLU → Dropout → BatchNorm
              → Linear(1)   → Sigmoid
```

### 1D-CNN (一维卷积神经网络)

```
输入 (16帧 x 96维) → Conv1D(64) → ReLU → MaxPool → Dropout
                   → Conv1D(32) → ReLU → MaxPool → Dropout
                   → Flatten → Linear(128) → ReLU → Dropout → Linear(1) → Sigmoid
```

## 安装依赖

首先安装新增的依赖：

```bash
uv sync
```

这将安装 PyTorch 和其他必要的库。

## 训练神经网络模型

### 基本用法

```bash
# 训练 MLP 模型（默认）
uv run python train_neural.py --model-type mlp

# 训练 1D-CNN 模型
uv run python train_neural.py --model-type cnn1d
```

### 高级选项

```bash
# 使用 GPU 加速训练
uv run python train_neural.py --model-type mlp --device cuda

# 调整训练参数
uv run python train_neural.py \
    --model-type mlp \
    --epochs 30 \
    --batch-size 512 \
    --learning-rate 5e-4

# 调整正负样本比例
uv run python train_neural.py \
    --model-type mlp \
    --pos-ratio 0.5 \
    --max-neg 60000

# 复用特征缓存（调参时）
uv run python train_neural.py \
    --model-type mlp \
    --reuse-cache
```

### 参数说明

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--model-type` | `mlp` | 模型类型：`mlp` 或 `cnn1d` |
| `--pos-ratio` | `1.0` | 正负样本比例，1.0=1:1 |
| `--max-neg` | `0` | 负样本上限，0=不限制 |
| `--n-augments` | `5` | 数据增强倍数 |
| `--epochs` | `20` | 训练轮数 |
| `--batch-size` | `256` | 批次大小 |
| `--learning-rate` | `1e-3` | 学习率 |
| `--device` | `cpu` | 训练设备：`cpu` 或 `cuda` |
| `--reuse-cache` | `False` | 复用特征缓存 |

## 实时检测

### 使用神经网络模型

```bash
# 使用 MLP 模型
uv run python demo_realtime_neural.py --model-type mlp

# 使用 1D-CNN 模型
uv run python demo_realtime_neural.py --model-type cnn1d

# 使用传统 SGD 模型（对比）
uv run python demo_realtime_neural.py --model-type sgd
```

### 高级选项

```bash
# 使用 GPU 加速推理
uv run python demo_realtime_neural.py --model-type mlp --use-gpu

# 自定义检测阈值
uv run python demo_realtime_neural.py --model-type mlp --threshold 0.7

# 列出音频设备
uv run python demo_realtime_neural.py --list-devices

# 指定音频设备
uv run python demo_realtime_neural.py --model-type mlp --device 1
```

## 模型评估

### 评估单个模型

```bash
# 评估 MLP 模型
uv run python evaluate_model.py --model-type mlp

# 评估 1D-CNN 模型
uv run python evaluate_model.py --model-type cnn1d

# 评估 SGD 模型
uv run python evaluate_model.py --model-type sgd
```

### 评估指标

评估脚本会生成以下指标和图表：

1. **准确率 (Accuracy)**：整体分类准确率
2. **ROC 曲线**：展示不同阈值下的 TPR 和 FPR
3. **DET 曲线**：展示 FAR 和 FRR 的权衡关系
4. **FAR-FRR 曲线**：找到等错误率 (EER) 点
5. **分类报告**：精确率、召回率、F1 分数

### 输出文件

评估结果保存在 `evaluation_results/` 目录：

```
evaluation_results/
├── roc_curve_mlp.png          # ROC 曲线
├── det_curve_mlp.png          # DET 曲线
├── far_frr_curve_mlp.png      # FAR-FRR 曲线
└── evaluation_summary_mlp.json # 详细评估结果
```

## 模型文件

训练完成后，模型文件保存在 `output/` 目录：

```
output/
├── xiaoju_wakeword_mlp.pkl              # MLP 模型
├── xiaoju_wakeword_mlp_metadata.json    # MLP 元数据
├── xiaoju_wakeword_cnn1d.pkl            # 1D-CNN 模型
├── xiaoju_wakeword_cnn1d_metadata.json  # 1D-CNN 元数据
└── xiaoju_wakeword.pkl                  # 传统 SGD 模型（兼容）
```

## 性能对比

### 预期性能提升

| 指标 | SGDClassifier | MLP | 1D-CNN |
|------|---------------|-----|--------|
| 准确率 | ~85% | ~92% | ~94% |
| ROC AUC | ~0.88 | ~0.95 | ~0.96 |
| EER | ~12% | ~7% | ~6% |
| 推理速度 | <1ms | ~2ms | ~3ms |

### 使用建议

- **MLP**：适合大多数场景，平衡了性能和速度
- **1D-CNN**：适合对时序结构敏感的场景，性能最好但稍慢
- **SGD**：适合资源受限的嵌入式设备

## 调参建议

### 数据增强

如果训练数据不足，可以增加数据增强倍数：

```bash
uv run python train_neural.py --n-augments 10
```

### 正负样本平衡

如果误唤醒率过高，可以增加负样本比例：

```bash
uv run python train_neural.py --pos-ratio 0.5 --max-neg 100000
```

### 模型复杂度

如果过拟合，可以减少隐藏层大小或增加 Dropout：

```python
# 在 models/neural_classifier.py 中修改
hidden_dims = [128, 64, 32]  # 减小网络
dropout = 0.5  # 增加 Dropout
```

### 学习率调整

如果训练不稳定，可以降低学习率：

```bash
uv run python train_neural.py --learning-rate 5e-4
```

## 故障排除

### 1. CUDA 内存不足

如果使用 GPU 训练时遇到内存不足：

```bash
# 减小批次大小
uv run python train_neural.py --batch-size 128 --device cuda
```

### 2. 模型不收敛

如果训练损失不下降：

- 检查学习率是否过高
- 增加训练轮数
- 检查数据是否平衡

### 3. 误唤醒率过高

如果实际使用中误唤醒率过高：

- 增加负样本数量
- 调整检测阈值
- 使用更复杂的模型（如 1D-CNN）

## 下一步优化

1. **集成 VAD**：减少静音段误触发
2. **噪声抑制**：提升嘈杂环境表现
3. **混响增强**：模拟远场场景
4. **模型量化**：减少模型大小和推理时间

## 参考资料

- [openWakeWord 官方文档](https://github.com/dscripka/openWakeWord)
- [PyTorch 文档](https://pytorch.org/docs/)
- [scikit-learn 文档](https://scikit-learn.org/)
