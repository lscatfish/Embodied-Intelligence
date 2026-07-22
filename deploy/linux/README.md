# 语音服务部署指南

架构：**EAI_BOX 只做音频采集/播放（bridge），所有推理（唤醒词/VAD/ASR/TTS）都在 PC 上运行**。

- PC 服务：FastAPI 应用，HTTP 与 WebSocket 共用 **8765 一个端口**（`/health`、`/v1/asr`、`/v1/tts`、`/v1/events`、`/v1/audio`）。
- EAI_BOX bridge：轻量 Python 包（`bridge_dist/`），只依赖 `sounddevice` + `websockets`，不含任何推理库。

两种部署场景：

| 场景 | PC 端 | EAI_BOX 端 |
| --- | --- | --- |
| A（当前实际使用） | Windows + uv venv + GPU | 远程 Linux（无外部网络），`bridge_dist/` + systemd |
| B | Linux + `setup.sh pc` | 同场景 A |

---

## 场景 A：Windows PC + 远程 EAI_BOX（实际部署流程）

调试期间持有 EAI_BOX 的 SSH 权限，完成部署后服务由 systemd 托管，SSH 可以断开。

### 第 1 步：PC 端环境

```powershell
# 项目根目录，Python 3.13 + uv
uv sync --extra speech-pc --extra dev
```

关键依赖版本（已在 `pyproject.toml` 锁定，不要手动升级）：

- `sherpa-onnx==1.13.0` — 其 pyd 按 ORT 1.24 ABI 编译
- `onnxruntime-gpu>=1.24,<1.25` — 匹配 CUDA 12.x；1.27 要求 CUDA 13

前置条件：

- NVIDIA 驱动 + CUDA Toolkit 12.x（`cudart64_12.dll` / `cublasLt64_12.dll` 在 PATH 上）
- cuDNN 9（如 `C:\Program Files\NVIDIA\CUDNN\v9.x\bin\12.x\x64`，代码会自动探测，无需加 PATH）

### 第 2 步：模型文件（不提交 Git）

确认以下 aubo_dev 官方资源存在：

- `aubo_dev/aubo_app/adapters/speech/resources/wakeup_xiaoyitx.table` — Azure 唤醒词模型（临时方案）
- `aubo_dev/aubo_app/adapters/speech/resources/silero_vad.onnx` — Silero VAD
- `aubo_dev/MODELS/asr/` — Qwen3-ASR（`conv_frontend.onnx`、`encoder.int8.onnx`、`decoder.int8.onnx`、`tokenizer/`）
- `aubo_dev/MODELS/tts/zh/zh_CN-huayan-medium.onnx` — Piper TTS

### 第 3 步：启动 PC 服务并自检

```powershell
uv run embodied-agent speech pc
```

另开终端验证：

```powershell
curl http://localhost:8765/health
# 期望: {"ready":true,"checks":{"pipeline":true,"vad":true,"keyword":true,"asr_encoder":true,"tts":true},...}
```

GPU 推理自检（可选）：

```powershell
uv run python -c "from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR; asr=Qwen3ASR('aubo_dev/MODELS/asr', provider='cuda'); print(asr.init_asr_engine()); print(asr.recognize('aubo_dev/src/learn/multi_brains/system_vioce/test_zh.wav'))"
# 期望: True 然后 [True, '你好，我是巨身智能机器人。']
```

### 第 4 步：传输 bridge 到 EAI_BOX

bridge 是独立目录，**只传 `bridge_dist/`，不传整个项目**：

```powershell
scp -r deploy/linux/bridge_dist <user>@<eai-box-ip>:~/MyProj/
```

`<user>` / `<eai-box-ip>` 按实际情况填写，不要写死在任何文件里。

### 第 5 步：EAI_BOX 端安装（通过本机代理下载依赖）

EAI_BOX 没有外部网络，pip 下载走本机 PC 的 HTTP 代理：

```powershell
# 本机 PC 上启动代理（监听 18080）
uv run --with proxy.py proxy.py --hostname 0.0.0.0 --port 18080
```

SSH 到 EAI_BOX 后执行：

```bash
cd ~/MyProj/bridge_dist
# setup.sh 会从 SSH_CONNECTION 自动探测本机 PC IP 并使用 http://<PC-IP>:18080 作为 pip 代理
./setup.sh
# 也可以显式指定：PROXY=http://<PC-IP>:18080 ./setup.sh
```

如缺少依赖：

```bash
sudo apt-get install python3.10-venv libportaudio2 alsa-utils
```

### 第 6 步：配置 bridge 连接参数

```bash
cd ~/MyProj/bridge_dist
cp .env.example .env
# 编辑 .env：
#   AUBO_SPEECH_BRIDGE_TARGET_HOST=<PC 的 IP>   （PC IP 会变，按当前实际填）
#   AUBO_SPEECH_PC_HTTP_PORT=8765
```

### 第 7 步：手动验证一次

```bash
./start.sh
# PC 服务日志应出现: "WebSocket /v1/audio" [accepted] 和 Bridge hello: ...
# Ctrl+C 停止
```

### 第 8 步：安装 systemd 用户服务（自启动 + 断 SSH 后存活）

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/eai-bridge.service <<'EOF'
[Unit]
Description=EAI_BOX Audio Bridge
After=network.target

[Service]
Type=simple
WorkingDirectory=%h/MyProj/bridge_dist
ExecStart=%h/MyProj/bridge_dist/venv/bin/python %h/MyProj/bridge_dist/eai_bridge.py
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
EOF

# 无图形会话的 SSH 里需要显式指定 runtime dir
export XDG_RUNTIME_DIR=/run/user/$(id -u)
systemctl --user daemon-reload
systemctl --user enable --now eai-bridge.service

# 允许用户服务在未登录时运行（断 SSH 后仍存活）
sudo loginctl enable-linger $USER
```

### 第 9 步：验证端到端

```bash
# EAI_BOX 上
systemctl --user status eai-bridge.service   # Active: active (running)
journalctl --user -u eai-bridge.service -f   # 应看到 connecting to ws://<PC-IP>:8765/v1/audio
```

PC 服务日志应持续无断连。之后可以断开 SSH，对着 EAI_BOX 麦克风说唤醒词测试。

---

## 场景 B：Linux PC 完整安装

```bash
# 只装推理端
deploy/linux/setup.sh pc
# 本机同时装两端（调试）
deploy/linux/setup.sh all

deploy/linux/start.sh pc      # 启动推理端
deploy/linux/stop.sh          # 停止
```

`setup.sh` 支持的环境变量：`PYTHON`（默认 python3.10）、`MIRROR`（默认清华镜像）、`PROXY`、`OFFLINE_WHEELS`（离线 wheel 目录）。`pc`/`all` 角色会把依赖传递带入的 CPU 版 `onnxruntime` 替换为 `onnxruntime-gpu>=1.24,<1.25`。

环境变量模板：`config/.env.example`，复制为项目根目录 `.env` 后按需修改。

---

## 常用运维命令

| 操作 | 命令 |
| --- | --- |
| 查看 bridge 状态 | `systemctl --user status eai-bridge.service` |
| 停止 bridge | `systemctl --user stop eai-bridge.service` |
| 重启 bridge | `systemctl --user restart eai-bridge.service` |
| 禁止开机自启 | `systemctl --user disable eai-bridge.service` |
| 看 bridge 日志 | `journalctl --user -u eai-bridge.service -n 50 --no-pager` |
| PC 健康检查 | `curl http://<PC-IP>:8765/health` |
| 跑语音测试 | `uv run pytest tests/speech -v` |

## 故障排查

1. **segfault + `The requested API version [xx] is not available ... Current ORT Version is: 1.17.1`**
   Win11 的 `C:\Windows\System32\onnxruntime.dll`（Windows ML, ORT 1.17.1）抢占了 sherpa-onnx 的 DLL 解析。`qwen3_asr.py` 已在 import 前预加载 venv 内的 `onnxruntime.dll` 解决，不要删那段预加载代码。

2. **`cudnn64_9.dll is missing` / `cublasLt64_xx.dll is missing`**
   CUDA provider 的依赖没找到。代码会自动探测 `CUDA_PATH`、`CUDNN_PATH` 及 `C:\Program Files\NVIDIA\...` 标准布局；若安装在非标准位置，设置 `CUDNN_PATH` 环境变量指向 cuDNN 根目录。

3. **bridge 一直 crash-restart，PC 日志没有任何连接**
   检查 `.env` 里 `AUBO_SPEECH_BRIDGE_TARGET_HOST` 是不是当前 PC IP；PC 防火墙是否放行 8765；两边是否在同一个局域网。

4. **bridge 连上但立刻断开，PC 日志 `TypeError: 'async for' requires ...`**
   旧代码问题（Starlette WebSocket 不支持 async-for），已修复，确保 PC 端代码是最新。

5. **远程 pip 下载失败**
   确认本机代理在跑（18080 端口），或改用 `OFFLINE_WHEELS=<目录> ./setup.sh` 离线安装。
