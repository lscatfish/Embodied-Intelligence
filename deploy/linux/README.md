# 语音服务部署指南

架构：**EAI_BOX 只做音频采集/播放（bridge），所有推理（唤醒词/VAD/ASR/TTS）都在 PC 上运行**。

- PC 服务：FastAPI 应用，HTTP 与 WebSocket 共用 **8765 一个端口**（`/health`、`/v1/asr`、`/v1/tts`、`/v1/events`、`/v1/audio`）。
- EAI_BOX bridge：轻量 Python 包（`bridge_dist/`），只依赖 `sounddevice` + `websockets`，不含任何推理库。

运行时行为（无需 Agent 即可观察）：

1. 唤醒词命中 → 0.1s 内向 bridge 发送预合成应答（`assets/speech/wakeup_reply.wav`，"我在"）
2. 应答播放期间 VAD 自动抑制（音频时长 + 0.4s），避免麦克风回声被当成命令
3. 命令语音 → VAD 截断 → GPU ASR 解码 → 事件发布到 `/v1/events`
4. 解码完 2s ASR 引擎自动卸载，显存归还基线（下次解码重载 ~4.3s）
5. 观察事件流：`uv run python scripts/watch_speech_events.py`

两种部署场景：

| 场景 | PC 端 | EAI_BOX 端 |
| --- | --- | --- |
| A（当前实际使用） | Windows + uv venv + GPU | 远程 Linux（无外部网络），`bridge_dist/` + systemd |
| B | Linux + `setup.sh pc` | 同场景 A |

---

## 场景 A：Windows PC + 远程 EAI_BOX（实际部署流程）

调试期间持有 EAI_BOX 的 SSH 权限，完成部署后服务由 systemd 托管，SSH 可以断开。

### 一键部署（推荐）

在本机 PC 上执行，通过 SSH 自动完成传输、装环境、写配置、装 systemd、启动：

```powershell
# 远程有外部网络时
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> deploy

# 远程无外部网络时（pip 走本机代理，需先启动代理：uv run --with proxy.py proxy --hostname 0.0.0.0 --port 18080）
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> deploy --proxy 18080
```

日常运维：

```powershell
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> status     # 状态
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> logs       # 最近 50 行日志
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> restart    # 重启
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> stop       # 停止
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> uninstall  # 完全卸载
```

说明：

- 不写死任何 IP/用户名，`<user>@<eai-box-ip>` 按实际传参
- PC 的 IP 由远端从 `SSH_CONNECTION` 自动探测，写入 `.env` 和 pip 代理地址
- 远程首次需手动装系统依赖：`sudo apt-get install python3.10-venv libportaudio2 alsa-utils`
- 免密需先 `ssh-copy-id <user>@<eai-box-ip>`，否则部署过程中会交互式询问密码

下面的手动分步流程与一键脚本完全等价，供理解原理或脚本不可用时参考。

### 手动分步流程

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

确认以下 `speech_models/` 模型文件存在：

- `speech_models/speech_resources/wakeup_xiaoyitx.table` — Azure 唤醒词模型（临时方案）
- `speech_models/speech_resources/silero_vad.onnx` — Silero VAD
- `speech_models/asr/` — Qwen3-ASR（`conv_frontend.onnx`、`encoder.int8.onnx`、`decoder.int8.onnx`、`tokenizer/`）
- `speech_models/tts/zh/zh_CN-huayan-medium.onnx` — Piper TTS

- `kws/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01/` — sherpa-onnx KWS 模型（encoder/decoder/joiner/tokens.txt，fp32 与 `.int8.onnx` 两套）
- `kws/keywords_xiaoju.txt` — KWS 关键词文件（PC 端 kws 引擎所需；盒子端经模型同步进 `~/MyProj/speech_models/kws/`）

唤醒应答音频 `assets/speech/wakeup_reply.wav` 已预合成并随仓库分发，无需模型生成。

### 第 2.5 步：关键环境变量（可选）

- `AUBO_SPEECH_ASR_PROVIDER`：`cuda`（默认）或 `cpu`
- `AUBO_SPEECH_ASR_IDLE_UNLOAD_S`：ASR 闲置多少秒后卸载释放显存（默认 `2`，`0` 关闭）。GPU 与 LLM/视觉模型共享时保持默认：解码完 2 秒显存归还基线（~1.8GB），下次解码一次性重载 ~4.3s
- `AUBO_SPEECH_WAKEUP_REPLY_PATH`：唤醒应答 WAV 路径（默认 `assets/speech/wakeup_reply.wav`）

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
uv run python -c "from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR; asr=Qwen3ASR('speech_models/asr', provider='cuda'); print(asr.init_asr_engine()); print(asr.recognize('hardware_refs/aubo_dev/src/learn/multi_brains/system_vioce/test_zh.wav'))"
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
uv run --with proxy.py proxy --hostname 0.0.0.0 --port 18080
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
# .env 已由 PC 端 GUI 编辑并随部署传送到此；如需手动调试，直接编辑：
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

环境变量模板：项目根目录的 `.env`，语音相关变量（`AUBO_SPEECH_*`）见项目 `README.md`「语音服务」章节。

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
| 跑语音测试 | `uv run pytest tests/embodied_agent/speech -v` |

## 完全卸载

一键方式（推荐）：

```powershell
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> uninstall
```

手动方式（SSH 到 EAI_BOX 执行）：

```bash
# 1. 停止并禁用服务
systemctl --user stop eai-bridge.service
systemctl --user disable eai-bridge.service

# 2. 删除 systemd 单元
rm ~/.config/systemd/user/eai-bridge.service
systemctl --user daemon-reload

# 3. 删除安装目录（含 venv 和日志）
rm -rf ~/MyProj/bridge_dist

# 4.（可选）卸载系统依赖
sudo apt-get remove python3.10-venv libportaudio2 alsa-utils

# 5.（可选）关闭 linger
sudo loginctl disable-linger $USER
```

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

6. **唤醒词识别后管线卡 ~10 秒才响应（历史问题，已修复）**
   Azure Python SDK 的 `KeywordRecognizer` 没有连续识别 API，`recognize_once` 会话自然结束后的拆除会在 SDK 内部阻塞约 10s。现方案：识别器与音频流常驻，检出事件后仅清标志位，重新武装放后台线程。不要改回每周期重建识别器的写法。

7. **ASR 把唤醒应答"我在"也识别进去了（历史问题，已修复）**
   应答音频经扬声器播出后被自家麦克风捕获。现方案：发送应答时开启 VAD 抑制窗口（音频时长 + 0.4s），窗口内音频不进入 VAD。

8. **显存持续增长（非泄漏）**
   onnxruntime CUDA arena 涨到"最长一句话"的峰值后封顶复用，不会无限涨；nvidia-smi 看不到 arena 内部空闲。服务默认在解码完 2s 后卸载 ASR 引擎（`AUBO_SPEECH_ASR_IDLE_UNLOAD_S`），显存回落基线 ~1.8GB，下次解码重载 ~4.3s。

---

## 盒子端推理（speech_dist）部署

架构：**盒子端推理模式下，唤醒/VAD/ASR/TTS 全部在 AI 盒子（aarch64 CPU）上运行**，PC 仅作为客户端连接盒子语音服务（8765，同一套 /v1/tts、/v1/events、/health 接口）。与上文"PC 端推理 + 盒子桥接"并列，由前端推理位置切换选择。

### 一键部署（CLI，推荐）

```powershell
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> deploy --package speech
# 模型损坏/版本不一致时强制全量重传：
uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> deploy --package speech --force-models
```

- 模型**增量同步**：SHA-256 manifest，首次全量约 1GB，之后只传缺失/变化文件；
- 无外部网络时加 `--proxy 18080`（PC 代理，机制与 bridge 一致）。

### 前端部署

推理位置切到"盒子端推理"后，EAI_BOX 面板的部署按钮自动以 speech 为目标（可勾选"强制重传模型"）。

### 模型布局

模型独立存放盒子 `~/MyProj/speech_models/`（与代码包分离，重部署代码不清模型）：

```
~/MyProj/speech_models/
├── asr/                    # Qwen3-ASR（conv_frontend/encoder.int8/decoder.int8/tokenizer）
├── speech_resources/       # silero_vad.onnx + wakeup_xiaoyitx.table
├── tts/zh/                 # zh_CN-huayan-medium.onnx(.json)
├── kws/                    # sherpa-onnx KWS 模型 + keywords_xiaoju.txt
└── speech/                 # wakeup_reply.wav 等预合成音频
```

### 服务与运维

- systemd 用户服务：`eai-speech.service`（部署器自动 enable-linger）；
- 端口：`0.0.0.0:8765`（HTTP/WS 同端口）；
- 日志：盒子端服务经 WS 推 PC 日志采集端口（默认 8081），source=speech；
- 状态：`uv run python deploy/linux/remote_deploy.py <user>@<eai-box-ip> status --package speech`；
- 环境变量、同步纪律与注意事项见 `deploy/linux/speech_dist/README.md`。
