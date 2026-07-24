# 分布式竞赛系统

## 系统架构

```
PC 端主控 (Socket 服务端) ←→ AI 盒子 (Socket 客户端)
     ↓
VisionMaster (拍照)
```

## 核心文件

### 1. PC 服务端 (`pc_real_server.py`)
- **功能**: Socket 服务端，接收 AI 盒子指令，调用 API 识别图片
- **特性**:
  - Socket 服务端
  - API 调用（Qwen-VL 和 Qwen-Plus）
  - 图片处理和识别
  - 发送结果给 AI 盒子

### 2. AI 盒子客户端 (`ai_box_real.py`)
- **功能**: 真实语音采集和 Socket 通信
- **特性**:
  - 语音唤醒（小具同学）
  - 语音识别（离线 ASR）
  - Socket 通信
  - 本地处理 chat 功能
  - 接收 PC 端结果并播报

### 3. AI 盒子语音模块 (`ai_box_voice.py`)
- **功能**: 离线语音识别和播报
- **特性**:
  - 语音唤醒（小具同学）
  - 离线 ASR（Qwen3-Sherpa-ONNX）
  - 离线 TTS（Piper）

### 4. 通信协议模块 (`distributed_protocol.py`)
- **功能**: 定义 AI 盒子与 PC 端通信格式
- **消息类型**:
  - `VOICE_COMMAND`: 语音指令
  - `TASK_RESULT`: 任务结果
  - `SPEAK_TEXT`: 播报文本
  - `HEARTBEAT`: 心跳检测

### 5. 通信测试 (`test_real_communication.py`)
- **功能**: 测试Socket 通信
- **特性**:
  - PC 端作为服务端运行
  - 模拟 AI 盒子客户端连接
  - 测试真实 API 调用

## 端口说明

本备选方案默认使用 **8766** 端口，避免与主线方案 `src/embodied_agent/` 的 PC HTTP 端口（8765）冲突。

主线方案和备选方案**不能同时运行**在同一个端口上。如果需要同时运行，请确保主线用 8765、备选用 8766。

## 本地大模型说明

本备选方案默认调用**本地 LM Studio**（`http://198.18.0.1:1234/v1`，OpenAI 兼容协议），不依赖云端 API，适合比赛现场无网络环境。

需要提前在 LM Studio 加载以下模型：
- 视觉模型：Qwen2-VL 系列（用于任务卡图片识别）
- 文本模型：Qwen2.5 系列（用于装配指令解析）

环境变量配置：
- `LM_STUDIO_BASE_URL`：LM Studio 服务地址，默认 `http://198.18.0.1:1234/v1`
- `LM_STUDIO_VLM_MODEL`：视觉模型名，默认 `qwen2-vl-7b-instruct`
- `LM_STUDIO_LLM_MODEL`：文本模型名，默认 `qwen2.5-7b-instruct`

## 使用方法

### 1. 启动 PC 端服务端
```powershell
cd C:\Embodied-Intelligence\distributed_competition
python pc_real_server.py --host 0.0.0.0 --port 8766
```

### 2. 获取 PC 端 IP 地址
```powershell
ipconfig
```
找到局域网 IP 地址，比如 `192.168.1.100`。

### 3. 启动 AI 盒子客户端
```bash
cd distributed_competition
python ai_box_real.py --pc-host 192.168.1.100 --pc-port 8766
```

### 4. 测试真实通信
```powershell
cd C:\Embodied-Intelligence\distributed_competition
python test_real_communication.py
```

## 真实工作流程

1. **AI 盒子语音唤醒**: "小具同学"
2. **AI 盒子语音识别**: 识别用户语音指令
3. **AI 盒子发送指令**: 通过 Socket 发送到 PC 端主控
4. **PC 端主控处理**:
   - 如果是 chat：AI 盒子本地处理
   - 如果是任务：PC 端调用 API 识别图片
5. **PC 端返回结果**: 通过 Socket 发送给 AI 盒子
6. **AI 盒子播报**: 语音播报识别结果

## 文件结构

```
distributed_competition/
├── __init__.py                 # 包初始化
├── ai_box_real.py             # AI 盒子客户端
├── ai_box_voice.py            # AI 盒子语音模块
├── pc_real_server.py          # PC 端服务端
├── distributed_protocol.py    # 通信协议模块
├── test_real_communication.py # 通信测试
├── README.md                  # 使用说明
├── qwen_apikey.txt            # API 密钥文件（仅云端模式使用，本地模式不需要）
├── image_test/                # 图片文件目录
│   ├── taskcard1.png         # 任务卡1图片
│   └── taskcard2.png         # 任务卡2图片
├── logs/                      # 日志目录
│   ├── ai_box/               # AI 盒子日志
│   └── pc/                   # PC 端日志
└── received_images/          # 接收的图片
```

## 依赖要求

### PC 端主控
- Python 3.8+
- openai（用于 API 调用）
- 图片文件（taskcard1.png, taskcard2.png）
- 本地 LM Studio 服务（需提前加载视觉和文本模型）

### AI 盒子
- Python 3.8+
- sounddevice
- numpy
- aubo_app（项目内部模块）

## 依赖关系说明

### 重要提醒
本系统依赖于项目内部的 `aubo_app` 模块，该模块包含语音识别和语音合成的核心功能。

### 完整文件结构
如果要发给别人使用，需要提供以下完整文件结构：

```
项目根目录/
├── aubo_dev/                    # 项目内部模块（必需）
│   └── aubo_app/               # 语音处理核心模块
│       └── adapters/
│           └── speech/         # 语音处理模块
│               ├── vad.py      # 语音活动检测
│               ├── qwen3_asr.py # 语音识别
│               └── tts_backends.py # 语音合成
├── distributed_competition/     # 分布式竞赛系统
│   ├── __init__.py
│   ├── ai_box_real.py          # AI 盒子客户端
│   ├── ai_box_voice.py         # AI 盒子语音模块
│   ├── pc_real_server.py       # PC 端服务端
│   ├── distributed_protocol.py # 通信协议模块
│   ├── test_real_communication.py # 通信测试
│   ├── README.md               # 使用说明
│   ├── qwen_apikey.txt         # API 密钥文件（仅云端模式使用，本地模式不需要）
│   ├── image_test/             # 图片文件目录
│   │   ├── taskcard1.png      # 任务卡1图片
│   │   └── taskcard2.png      # 任务卡2图片
│   ├── logs/                   # 日志目录
│   └── received_images/        # 接收的图片
└── MODELS/                      # 语音模型文件（必需）
    ├── asr/                    # 语音识别模型
    └── tts/                    # 语音合成模型
```

### 必需的外部依赖
1. **aubo_app 模块**: 包含语音识别（ASR）和语音合成（TTS）功能
2. **MODELS 文件夹**: 包含语音模型文件
3. **Python 包**: openai, sounddevice, numpy

### 安装依赖
```bash
pip install openai sounddevice numpy
```

### 注意事项
- 如果没有 `aubo_app` 模块，AI 盒子的语音功能将无法工作
- 如果没有 `MODELS` 文件夹，语音识别和语音合成将无法工作
- PC 端主控不依赖 `aubo_app` 模块，可以独立运行

## 网络要求

1. **同一网络**: PC 端主控和 AI 盒子必须在同一个局域网内
2. **IP 地址**: 需要知道 PC 端主控的局域网 IP 地址
3. **端口开放**: PC 端主控需要开放 8766 端口
4. **防火墙**: PC 端主控防火墙需要允许 8766 端口的连接

## 必需文件

### PC 端主控需要
1. **图片文件**: `image_test/` 目录下的任务卡图片（taskcard1.png, taskcard2.png）
2. **本地 LM Studio**: 需提前启动并加载视觉和文本模型

### AI 盒子需要
1. **语音模型**: aubo_app 模块中的 ASR 和 TTS 模型
2. **音频设备**: 麦克风和扬声器

## 故障排除

### 语音模块问题
- 检查麦克风连接
- 确认模型文件存在
- 查看日志文件（用户目录下的 `ai_box_logs` 或 `pc_logs`）

### 网络连接问题
- 检查 IP 地址和端口
- 确认防火墙设置
- 测试网络连通性：`ping 对方IP地址`

### API 调用问题
- 检查本地 LM Studio 是否已启动
- 确认 LM Studio 已加载视觉和文本模型
- 检查 LM Studio 服务地址是否正确（默认 `http://198.18.0.1:1234/v1`）
- 查看日志文件获取详细错误信息

### 权限问题
- 日志文件现在保存在用户目录下，避免权限问题
- 确保有足够的磁盘空间

## 注意事项

1. **谁做主控**: 谁就运行 `pc_real_server.py`
2. **AI 盒子**: 连接到做主控的电脑的 IP 地址
3. **通信**: 通过 Socket 在 8766 端口进行
4. **真实语音**: AI 盒子真实录音和播报
5. **任务状态**: AI 盒子在执行任务时会停止录音，任务完成后恢复录音

## 许可证

MIT License