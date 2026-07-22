# Linux 部署说明

本目录提供在 Linux 上使用 Python 3.10 原生虚拟环境部署语音服务的脚本。

## 目录结构

```
deploy/linux/
├── setup.sh              # 创建 venv 并安装依赖
├── start.sh              # 拉起服务并保持运行
├── stop.sh               # 停止服务
├── config/
│   └── .env.example      # 环境变量模板
└── logs/                 # 运行日志（自动生成，不提交 Git）
```

## 快速开始

### 1. 准备模型文件

将模型文件放到项目根目录，**不要提交到 Git**：

- `resources/xiaojutongxue.ppn` — Porcupine 唤醒词模型
- `resources/silero_vad.onnx` — Silero VAD 模型
- `MODELS/asr/` — Qwen3-ASR 模型目录（需包含 `tokenizer/tokens.txt`）
- `MODELS/tts/zh/zh_CN-huayan-medium.onnx` — Piper TTS 模型

### 2. 配置环境变量

```bash
cp deploy/linux/config/.env.example .env
# 编辑 .env，填写 PC IP、模型路径等
```

### 3. 安装环境

```bash
# PC 推理端
deploy/linux/setup.sh pc

# EAI_BOX 桥接端
deploy/linux/setup.sh bridge

# 本机测试（同时安装两者）
deploy/linux/setup.sh all
```

脚本会：

- 使用 `python3.10 -m venv` 创建 `venv/`
- 使用清华 PyPI 镜像安装依赖
- 以 editable 模式安装本包

可通过环境变量覆盖默认行为：

```bash
PYTHON=python3.10 MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple deploy/linux/setup.sh pc
```

### 4. 启动服务

```bash
# PC 推理端
deploy/linux/start.sh pc

# EAI_BOX 桥接端
deploy/linux/start.sh bridge

# 本机同时启动两者（调试用）
deploy/linux/start.sh all
```

`start.sh` 会：

- 在后台启动服务
- 将日志写入 `logs/pc_service.log` 和 `logs/eai_bridge.log`
- 保持前台运行，直到按 `Ctrl+C` 或收到 `SIGTERM`
- 退出时自动终止所有子进程

### 5. 停止服务

```bash
deploy/linux/stop.sh
```

## EAI_BOX 播放说明

EAI_BOX 端现在使用 ALSA `aplay` 播放 WAV 文件，不再依赖 `sounddevice` 的播放能力。请确保目标设备已安装 `alsa-utils`：

```bash
sudo apt-get install alsa-utils
```

若默认声卡不是 `default`，可在 `src/embodied_agent/speech/eai_bridge.py` 中修改 `AplayPlayer` 的 `aplay -D default` 参数。

## 调试

查看日志：

```bash
tail -f logs/pc_service.log
tail -f logs/eai_bridge.log
```

手动进入虚拟环境：

```bash
source venv/bin/activate
embodied-agent speech pc
```

