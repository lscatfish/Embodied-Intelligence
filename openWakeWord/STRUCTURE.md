# 📁 项目结构说明

## 整理后的目录结构

```
openWakeWord/
│
├── 📂 scripts/              # 所有可执行脚本
│   ├── 📂 training/         # 训练相关脚本
│   │   ├── train_model.py           # SGD 基线模型训练
│   │   ├── train_neural.py          # 神经网络训练 (MLP/CNN)
│   │   ├── train_enhanced.py        # 增强版训练（混响+远场+噪声）
│   │   └── optimize_model.py        # 超参数优化
│   │
│   ├── 📂 evaluation/       # 评估相关脚本
│   │   ├── evaluate_model.py        # 单模型评估
│   │   ├── generate_evaluation_report.py  # 综合评估报告
│   │   └── test_offline.py          # 离线验证
│   │
│   ├── 📂 demo/             # 实时演示脚本
│   │   ├── demo_realtime.py         # 基础实时检测
│   │   ├── demo_realtime_vad.py     # VAD 增强版
│   │   ├── demo_realtime_neural.py  # 神经网络版
│   │   ├── demo_realtime_enhanced.py    # 完整增强版
│   │   └── demo_realtime_monitored.py   # 带监控版
│   │
│   └── 📂 tools/            # 工具脚本
│       ├── manage_models.py         # 模型版本管理
│       ├── quick_start.py           # 交互式快速启动
│       └── run_tests.py             # 测试运行器
│
├── 📂 src/                  # 核心模块（Python 包）
│   ├── 📂 api/              # WebSocket API
│   │   ├── websocket_server.py
│   │   └── websocket_client.py
│   │
│   ├── 📂 augmentation/     # 数据增强模块
│   │   ├── reverb_simulator.py      # 混响模拟
│   │   ├── far_field_simulator.py   # 远场模拟
│   │   └── noise_mixer.py           # 噪声混合
│   │
│   ├── 📂 detector/         # 检测器模块
│   │   ├── wakeword_detector.py     # 基础检测器
│   │   ├── enhanced_detector.py     # 增强检测器
│   │   ├── vad_processor.py         # VAD 处理器
│   │   └── noise_suppressor.py      # 噪声抑制
│   │
│   ├── 📂 models/           # 模型定义 + 预训练模型
│   │   ├── neural_classifier.py     # 神经网络分类器
│   │   ├── model_manager.py         # 模型管理器
│   │   ├── melspectrogram.onnx      # 预训练模型 (1.1 MB)
│   │   └── embedding_model.onnx     # 预训练模型 (1.3 MB)
│   │
│   ├── 📂 monitoring/       # 性能监控
│   │   ├── performance_monitor.py
│   │   └── metrics_collector.py
│   │
│   └── 📂 tests/            # 单元测试
│       ├── test_detector.py
│       ├── test_models.py
│       └── test_integration.py
│
├── 📂 docs/                 # 文档
│   ├── README.md                    # 项目说明
│   ├── NEURAL_MODEL_GUIDE.md        # 神经网络模型指南
│   └── OPTIMIZATION_GUIDE.md        # 优化方案文档
│
├── 📂 train_data/           # 训练数据
│   ├── *.m4a / *.wav                # 正样本
│   ├── negative/                    # 负样本-自有
│   ├── quiet/                       # 负样本-静音
│   ├── ESC-50-master/               # 负样本-ESC 环境音
│   └── Mandarin_Chinese_Conversational_Speech_Corpus/  # 负样本-普通话
│
├── 📂 output/               # 训练产物
│   ├── xiaoju_wakeword.pkl          # 训练好的模型
│   ├── feature_cache/               # 特征缓存
│   └── features.dat                 # 特征 memmap
│
├── 📂 openWakeWord/         # 官方仓库 submodule
│
├── 📄 pyproject.toml        # 项目配置
├── 📄 uv.lock               # 依赖锁定
├── 📄 AGENTS.md             # AI 助手指南
└── 📄 STRUCTURE.md          # 本文件
```

## 🚀 常用命令

> **注意**：`scripts/` 下的脚本通过 `from src.xxx import ...` 导入模块，运行时需要 `PYTHONPATH=.`。
> 根目录的 `train_model.py` / `demo_realtime.py` / `test_offline.py` 是自包含的快捷入口，不需要 PYTHONPATH。

### 训练模型

```bash
# SGD 基线模型（快速验证，自包含无需 PYTHONPATH）
uv run python train_model.py --max-neg 60000 --neg-mix 1:2:2:1

# 神经网络模型（需要 PYTHONPATH）
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type mlp --reuse-cache
PYTHONPATH=. uv run python scripts/training/train_neural.py --model-type cnn1d --reuse-cache

# 增强版模型（混响+远场+噪声增强，需重新提取特征）
PYTHONPATH=. uv run python scripts/training/train_enhanced.py --model-type mlp --max-neg 60000 --neg-mix 1:2:2:1
```

### 评估模型

```bash
# 评估单个模型
PYTHONPATH=. uv run python scripts/evaluation/evaluate_model.py --model-type cnn1d

# 生成综合评估报告
PYTHONPATH=. uv run python scripts/evaluation/generate_evaluation_report.py --models sgd mlp cnn1d

# 离线测试（自包含）
uv run python test_offline.py
```

### 实时检测

```bash
# 基础实时检测（自包含）
uv run python demo_realtime.py

# 神经网络版（支持 mlp/cnn1d/sgd 切换）
PYTHONPATH=. uv run python scripts/demo/demo_realtime_neural.py --model-type cnn1d

# VAD 增强版
PYTHONPATH=. uv run python scripts/demo/demo_realtime_vad.py --model-type cnn1d

# 完整增强版
PYTHONPATH=. uv run python scripts/demo/demo_realtime_enhanced.py --model-type cnn1d

# 带性能监控
PYTHONPATH=. uv run python scripts/demo/demo_realtime_monitored.py --model-type cnn1d
```

### 工具

```bash
# 交互式快速启动（推荐新手）
uv run python scripts/tools/quick_start.py

# 模型版本管理
uv run python scripts/tools/manage_models.py list

# 运行测试
uv run python scripts/tools/run_tests.py
```

## 📝 整理说明

### 主要变更

1. **脚本分类**：将 13 个 Python 脚本按功能分类到 `scripts/` 的 4 个子目录
2. **模块集中**：将 6 个核心模块目录移到 `src/` 下，形成标准 Python 包结构
3. **文档归档**：将 3 个 Markdown 文档移到 `docs/` 目录
4. **路径更新**：更新所有脚本中的路径引用，使用 `PROJECT_ROOT` 统一定位

### 路径引用规则

所有脚本现在使用以下方式定位项目根目录：

```python
PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
TRAIN_DATA_DIR = PROJECT_ROOT / "train_data"
OUTPUT_DIR = PROJECT_ROOT / "output"
```

### 导入规则

从 `src/` 导入模块时，使用 `src.` 前缀：

```python
from src.models.neural_classifier import WakeWordClassifier
from src.detector.enhanced_detector import EnhancedWakeWordDetector
from src.augmentation import ReverbSimulator
```

## 🎯 优势

1. **结构清晰**：按功能分类，易于查找和维护
2. **符合规范**：遵循 Python 项目的标准目录结构
3. **易于扩展**：新脚本可以轻松添加到对应分类目录
4. **便于协作**：团队成员可以快速理解项目组织方式
5. **根目录干净**：只保留配置文件，不再杂乱

## 📚 更多信息

- 详细使用说明：参见 [docs/README.md](docs/README.md)
- 神经网络模型：参见 [docs/NEURAL_MODEL_GUIDE.md](docs/NEURAL_MODEL_GUIDE.md)
- 优化方案：参见 [docs/OPTIMIZATION_GUIDE.md](docs/OPTIMIZATION_GUIDE.md)
