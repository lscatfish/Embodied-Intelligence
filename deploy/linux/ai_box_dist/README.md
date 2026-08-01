# AI 盒子分布式客户端

AI 盒子负责语音唤醒+ASR+TTS，通过 TCP Socket 连接 PC 主控，把识别后的文本指令发给 PC 执行任务。

## 网络拓扑

```
[AI 盒子] ←有线→ [交换机] ←有线→ [PC 主控]
  语音唤醒/ASR/TTS                    RobotService/VisionService/AIClient
  Socket 客户端                      Socket 服务端 (:8766)
```

## 依赖

### Python 包
- sounddevice（音频采集）
- numpy
- pydantic / pydantic-settings
- piper-tts（离线 TTS 语音合成）

### 外部模块
- `aubo_app`：语音处理核心模块（VAD/ASR/TTS），需从项目根目录的 `aubo_dev/` 获取
- `MODELS/`：语音模型文件（ASR + TTS）

### 系统依赖
- Python 3.8+
- portaudio19（sounddevice 依赖）
- ffmpeg 或 mpv（音频播放）

## 安装

```bash
# 在 AI 盒子上执行
cd ai_box_dist
bash setup.sh
```

## 运行

### 前台运行（调试用）

```bash
source venv/bin/activate
python ai_box_client.py --pc-host 192.168.1.100 --pc-port 8766
```

### systemd 服务

```bash
# 安装服务单元
mkdir -p ~/.config/systemd/user
cp ai-box-client.service ~/.config/systemd/user/

# 启用 lingering（允许用户服务未登录存活）
sudo loginctl enable-linger $(whoami)

# 启动
systemctl --user daemon-reload
systemctl --user start ai-box-client
systemctl --user status ai-box-client

# 查看日志
journalctl --user -u ai-box-client -f
```

## 配置

编辑 `.env` 文件：

| 配置项 | 说明 | 默认值 |
|--------|------|--------|
| `AI_BOX_PC_HOST` | PC 主控 IP | 192.168.1.100 |
| `AI_BOX_PC_PORT` | PC 服务端口 | 8766 |
| `AI_BOX_SAMPLE_RATE` | 采样率 | 16000 |
| `AI_BOX_VAD_THRESHOLD` | VAD 阈值 | 0.35 |
| `AI_BOX_WAKEUP_TIMEOUT_S` | 唤醒等待超时 | 60 |
| `AI_BOX_HEARTBEAT_INTERVAL_S` | 心跳间隔 | 10 |

## 通信协议

JSON over TCP，LF 分隔。

| 方向 | 消息类型 | 说明 |
|------|----------|------|
| 盒子→PC | `voice_command` | 语音指令文本 |
| 盒子→PC | `wakeup_detected` | 唤醒通知 |
| 盒子→PC | `heartbeat` | 心跳 |
| 盒子→PC | `tts_finished` | 播报完成 |
| PC→盒子 | `speak_text` | 播报文本 |
| PC→盒子 | `speak_file` | 播报语音文件 |
| PC→盒子 | `task_result` | 任务结果 |

## 故障排除

- **麦克风无法打开**：检查 `arecord -l` 是否列出设备，安装 `portaudio19-dev`
- **ASR 模型缺失**：确认 `MODELS/asr/` 下有 `conv_frontend.onnx`、`encoder.int32.onnx`、`decoder.int32.onnx`、`tokenizer/`
- **VAD 模型缺失**：确认 `resources/silero_vad.onnx` 存在
- **TTS 不可用**：确认 `piper-tts` 已安装（`pip list | grep piper`），Piper TTS 模型已安装，`aubo_app` 的 `tts_backends` 可正常导入
- **连接 PC 失败**：检查 `AI_BOX_PC_HOST` 和 `AI_BOX_PC_PORT`，确认 PC 端 `embodied-agent serve` 已启动且 `speech_mode=distributed`
