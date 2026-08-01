# AI 盒子刷机部署使用指南

考虑到比赛现场中可能会面对一个已经刷机后的AI盒子，因此本文档面向"拿到一台刷机后的 AI 盒子，从零部署到能跑"的场景。涵盖系统依赖安装、文件导入、配置、启动、验证全流程。

## 目录

- [架构概览](#架构概览)
- [前置条件](#前置条件)
- [第 1 步：系统依赖安装](#第-1-步系统依赖安装)
- [第 2 步：导入文件到盒子](#第-2-步导入文件到盒子)
- [第 3 步：安装 Python 依赖](#第-3-步安装-python-依赖)
- [第 4 步：配置 .env](#第-4-步配置-env)
- [第 5 步：手动启动验证](#第-5-步手动启动验证)
- [第 6 步：安装 systemd 自启动](#第-6-步安装-systemd-自启动)
- [第 7 步：端到端验证](#第-7-步端到端验证)
- [PC 端配套配置](#pc-端配套配置)
- [冒烟联调（无真实硬件）](#冒烟联调无真实硬件)
- [故障排查](#故障排查)
- [完全卸载](#完全卸载)

---

## 架构概览

```
[AI 盒子] ←有线→ [交换机] ←有线→ [PC 主控]
  语音唤醒/ASR/TTS                    RobotService/VisionService/AIClient
  TCP 客户端                          TCP 服务端 (:8766)
```

AI 盒子负责语音全链路（唤醒词检测 + VAD + ASR + TTS），通过 TCP Socket 连接 PC 主控。PC 做主控（Socket 服务端），接收盒子的语音指令文本，执行任务后把播报文本回传给盒子合成播放。

数据流：
1. 盒子检测到唤醒词 → 发 `wakeup_detected` 给 PC
2. 盒子录音 → ASR 识别 → 发 `voice_command`（识别文本）给 PC
3. PC 调大模型判断意图 → 执行任务 → 发 `speak_text`（播报文本）给盒子
4. 盒子 TTS 合成并播放 → 发 `tts_finished` 给 PC

---

## 前置条件

### 盒子端

- 已刷机的 Linux 系统（Ubuntu 20.04 / 22.04，ARM 或 x86 均可）
- Python 3.8+（推荐 3.10）
- 有线网卡已接入交换机
- 麦克风和扬声器已连接
- 能 ping 通 PC 主控的 IP

### PC 端

- 项目代码已 clone 到本地
- `uv` 已安装
- 已执行 `uv sync --extra speech --extra dev --extra vision`
- 有线网卡已接入交换机

### 需要准备的文件

| 文件/目录 | 说明 | 来源 |
|-----------|------|------|
| `deploy/linux/ai_box_dist/` | 盒子端客户端代码 | 项目仓库 |
| `aubo_dev/` | 语音处理核心模块（含 `aubo_app` 包） | 项目内部，含 VAD/ASR/TTS 实现 |
| `MODELS/asr/` | ASR 模型文件 | Qwen3 语音模型 |
| `MODELS/tts/` | TTS 模型文件 | Piper 中文语音模型 |
| `assets/speech/` | 预合成提示音 WAV 文件 | 项目 `assets/speech/` 目录 |

---

## 第 1 步：系统依赖安装

SSH 到盒子（或直接接显示器键盘），安装系统级依赖：

```bash
# 更新包管理器
sudo apt-get update

# 安装基础工具
sudo apt-get install -y python3 python3-venv python3-pip

# 安装音频相关依赖（sounddevice 需要 portaudio，播放器需要 aplay/ffmpeg）
sudo apt-get install -y python3-dev libportaudio2 alsa-utils ffmpeg

# 安装 SSH 服务（如果没装，方便后续远程操作）
sudo apt-get install -y openssh-server
sudo systemctl enable --now ssh

# 验证
python3 --version          # 应 >= 3.8
arecord -l                 # 应列出麦克风设备
aplay -l                   # 应列出扬声器设备
```

如果 `arecord -l` 没有设备，检查 USB 麦克风是否插好、ALSA 是否识别。

---

## 第 2 步：导入文件到盒子

### 2.1 目录结构规划

盒子上的最终目录结构如下（`~/` 为用户 home 目录）：

```
~/
├── ai_box_dist/              # 盒子端客户端（从项目 deploy/linux/ai_box_dist/ 复制）
│   ├── ai_box_client.py
│   ├── config.py
│   ├── protocol.py
│   ├── __init__.py
│   ├── requirements.txt
│   ├── setup.sh
│   ├── start.sh
│   ├── stop.sh
│   ├── ai-box-client.service
│   ├── .env                  # 配置文件（第 4 步编辑）
│   └── venv/                 # Python 虚拟环境（第 3 步创建）
├── aubo_dev/                 # 语音处理核心模块
│   └── aubo_app/
│       └── adapters/
│           └── speech/
│               ├── vad.py
│               ├── qwen3_asr.py
│               ├── tts_backends.py
│               └── resources/
│                   └── silero_vad.onnx    # VAD 模型
├── MODELS/                   # 语音模型文件
│   ├── asr/                  # ASR 模型
│   │   ├── conv_frontend.onnx
│   │   ├── encoder.int8.onnx
│   │   ├── decoder.int8.onnx
│   │   └── tokenizer/
│   └── tts/                  # TTS 模型
│       └── zh_CN-huayan-medium.onnx
│       └── zh_CN-huayan-medium.onnx.json
└── assets/
    └── speech/               # 预合成提示音（可选，分布式模式下用 TTS 合成代替）
        ├── wakeup_reply.wav
        ├── start_task1.wav
        ├── start_task2.wav
        ├── task_done.wav
        ├── all_done.wav
        ├── card_failed.wav
        ├── not_clear.wav
        └── stopped.wav
```

### 2.2 从 PC 传输文件到盒子

在 PC 上执行（`cd` 到项目根目录后再用相对路径，`<box-user>` 和 `<box-ip>` 替换为实际值）：

```bash
# 先 cd 到项目根目录（即 deploy/linux/ai_box_dist 的父级的父级目录），路径自行替换：
#   Windows PowerShell: cd C:\path\to\Embodied-Intelligence
#   Windows CMD:         cd C:\path\to\Embodied-Intelligence
#   Linux/Mac:           cd /path/to/Embodied-Intelligence

# 传输 ai_box_dist 客户端代码（bash/Linux 用 / 分隔，PowerShell 也支持）
scp -r deploy/linux/ai_box_dist <box-user>@<box-ip>:~/

# 传输 aubo_dev 语音模块（含 aubo_app 包）
scp -r aubo_dev <box-user>@<box-ip>:~/

# 传输语音模型文件
scp -r MODELS <box-user>@<box-ip>:~/

# 传输预合成提示音（可选）
scp -r assets/speech <box-user>@<box-ip>:~/assets/speech
```

**这种写法的好处**：把项目目录复制到任何位置都能用，不需要改文档里的路径。

如果盒子没有外部网络、scp 也走不通，用 U 盘拷贝：
1. PC 上把上述目录复制到 U 盘
2. U 盘插到盒子
3. 盒子上 `cp -r /media/usb/ai_box_dist ~/` 等

### 2.3 验证文件完整性

在盒子上执行：

```bash
# 确认关键文件存在
ls ~/ai_box_dist/ai_box_client.py
ls ~/aubo_dev/aubo_app/adapters/speech/vad.py
ls ~/aubo_dev/aubo_app/adapters/speech/qwen3_asr.py
ls ~/aubo_dev/aubo_app/adapters/speech/tts_backends.py
ls ~/aubo_dev/aubo_app/adapters/speech/resources/silero_vad.onnx
ls ~/MODELS/asr/conv_frontend.onnx
ls ~/MODELS/asr/encoder.int8.onnx
ls ~/MODELS/asr/decoder.int8.onnx
ls ~/MODELS/asr/tokenizer/
ls ~/MODELS/tts/zh_CN-huayan-medium.onnx
ls ~/MODELS/tts/zh_CN-huayan-medium.onnx.json
```

所有 `ls` 都不报错才算文件齐全。

---

## 第 3 步：安装 Python 依赖

```bash
cd ~/ai_box_dist

# 运行安装脚本（自动创建 venv、安装依赖、校准时间）
./setup.sh
```

`setup.sh` 做的事：
1. 检查 Python 3 是否可用
2. 创建 `venv/` 虚拟环境
3. 校准系统时间（嵌入式板子可能无 RTC）
4. `pip install -r requirements.txt` 安装依赖

如果盒子没有外部网络，pip 下载会失败。两种解决办法：

### 办法 A：通过 PC 代理

在 PC 上启动 HTTP 代理：
```powershell
uv run --with proxy.py proxy --hostname 0.0.0.0 --port 18080
```

在盒子上指定代理安装：
```bash
cd ~/ai_box_dist
PROXY=http://<PC-IP>:18080 ./setup.sh
```

### 办法 B：离线 wheel 包

在 PC 上下载 wheel 包，传到盒子离线安装：
```powershell
# PC 上下载
mkdir wheels
pip download -r deploy\linux\ai_box_dist\requirements.txt -d wheels
scp -r wheels <box-user>@<box-ip>:~/

# 盒子上离线安装
cd ~/ai_box_dist
OFFLINE_WHEELS=~/wheels ./setup.sh
```

### 手动安装（如果 setup.sh 不可用）

```bash
cd ~/ai_box_dist
python3 -m venv venv
source venv/bin/activate
pip install sounddevice numpy pydantic pydantic-settings piper-tts
```

注意：`aubo_app` 不通过 pip 安装，它靠 `ai_box_client.py` 启动时自动搜索 `~/aubo_dev/` 目录并加入 `sys.path`。`sherpa-onnx`、`onnxruntime` 等推理依赖由 `aubo_app` 管理，需确认 `aubo_dev` 目录下已装好。

---

## 第 4 步：配置 .env

编辑盒子上的 `~/ai_box_dist/.env`：

```bash
nano ~/ai_box_dist/.env
```

关键字段（按实际网络环境修改）：

```ini
# PC 主控地址（盒子通过交换机连 PC）
AI_BOX_PC_HOST=192.168.1.150          # ← 改成 PC 的实际有线 IP
AI_BOX_PC_PORT=8766

# 音频参数（一般不用改）
AI_BOX_SAMPLE_RATE=16000
AI_BOX_CHANNELS=1
AI_BOX_SAMPLE_WIDTH=2
AI_BOX_CHUNK_MS=100

# 超时（秒）
AI_BOX_WAKEUP_TIMEOUT_S=60            # 唤醒等待超时
AI_BOX_ASR_START_TIMEOUT_S=10         # ASR 开始说话超时
AI_BOX_ASR_MAX_RECORD_SECONDS=10      # ASR 最大录音时长
AI_BOX_RECONNECT_INTERVAL_S=3         # 断线重连间隔
AI_BOX_HEARTBEAT_INTERVAL_S=10        # 心跳发送间隔

# 语音模型路径（相对于 aubo_dev 目录）
AI_BOX_VAD_THRESHOLD=0.35             # VAD 触发阈值（越小越灵敏）
AI_BOX_ASR_MODEL_DIR=./MODELS/asr     # ASR 模型目录
AI_BOX_VAD_MODEL_PATH=./aubo_app/adapters/speech/resources/silero_vad.onnx
AI_BOX_TTS_BACKEND=piper              # TTS 后端
AI_BOX_TTS_MODEL_PATH=./MODELS/tts    # TTS 模型路径

# 预合成语音（分布式模式下用 TTS 合成代替，此目录可为空）
AI_BOX_SPEECH_ASSETS_DIR=./assets/speech
```

确认 PC 的 IP：
```powershell
# PC 上执行
ipconfig
# 找"以太网"网卡的 IPv4 地址
```

---

## 第 5 步：手动启动验证

先在前台手动跑一次，确认无报错：

```bash
cd ~/ai_box_dist
source venv/bin/activate
python ai_box_client.py --pc-host <PC-IP> --pc-port 8766
```

正常启动应看到：

```
[INFO] ai_box: aubo_app 模块目录: <用户 home>/aubo_dev
[INFO] ai_box: VAD 模型: <用户 home>/aubo_dev/aubo_app/adapters/speech/resources/silero_vad.onnx
[INFO] ai_box: ASR 模型: <用户 home>/MODELS/asr
[INFO] ai_box: 加载 VAD 模型...
[INFO] ai_box: 加载 ASR 模型（Qwen3）...
[INFO] ai_box: 语音模块初始化完成
[INFO] ai_box: 已连接 PC: <PC-IP>:8766
```

如果出现 `语音模块初始化失败，退出`，看上面的具体错误行：
- `未找到 aubo_app` → `~/aubo_dev/` 目录不存在或结构不对
- `VAD 模型缺失` → `silero_vad.onnx` 文件不在
- `ASR 模型目录缺失` → `~/MODELS/asr/` 不存在或文件不全
- `TTS 初始化失败` → Piper TTS 模型缺失或 `tts_backends` 导入失败
- `TTS 播报失败: piper is not installed` → `piper-tts` Python 包未安装，检查 `pip list | grep piper`，重新运行 `setup.sh` 或手动 `pip install piper-tts`
- `语音模块导入失败` → `aubo_app` 内部依赖（sherpa-onnx 等）未装

确认 `已连接 PC` 后，对着麦克风喊"小具同学"，应看到：

```
[INFO] ai_box: 听到: 小具同学
[INFO] ai_box: 检测到唤醒词!
[INFO] ai_box: 收到播报文本: 我已就绪，请下达指令
```

且能听到扬声器播放"我已就绪，请下达指令"。然后说"执行任务一"，应看到：

```
[INFO] ai_box: 识别指令: 请执行任务一
[INFO] ai_box: 收到播报文本: 开始执行任务一，场景识别
```

PC 端日志（`serve` 的输出）应同步出现 `box_connect`、`wakeup`、`voice_command`、`speak_file` 等。确认全链路通后 `Ctrl+C` 停止。

---

## 第 6 步：安装 systemd 自启动

手动验证通过后，安装为系统服务，实现开机自启 + 断 SSH 后存活：

```bash
# 安装 systemd 用户服务
mkdir -p ~/.config/systemd/user
cp ~/ai_box_dist/ai-box-client.service ~/.config/systemd/user/

# 允许用户服务在未登录时运行（断 SSH 后仍存活）
sudo loginctl enable-linger $USER

# 重载 systemd 并启动
systemctl --user daemon-reload
systemctl --user enable --now ai-box-client

# 查看状态
systemctl --user status ai-box-client
# 应显示 Active: active (running)
```

日常运维命令：

| 操作 | 命令 |
|------|------|
| 查看状态 | `systemctl --user status ai-box-client` |
| 停止 | `systemctl --user stop ai-box-client` |
| 重启 | `systemctl --user restart ai-box-client` |
| 看日志 | `journalctl --user -u ai-box-client -f` |
| 看最近 50 行 | `journalctl --user -u ai-box-client -n 50 --no-pager` |
| 禁止开机自启 | `systemctl --user disable ai-box-client` |

---

## 第 7 步：端到端验证

1. PC 端启动 `uv run embodied-agent serve`
2. 确认 PC 日志出现 `box_connect: AI 盒子连接: <box-ip>:xxxxx`
3. 对着盒子麦克风喊"小具同学"
4. 听到"我已就绪，请下达指令"
5. 说"执行任务一"
6. 听到"开始执行任务一，场景识别"
7. 机械臂移动、拍照、大模型识别
8. 听到场景识别结果播报
9. 听到"任务已完成"

全链路通过即部署成功。

---

## PC 端配套配置

PC 端 `.env` 需与盒子端配置对应：

```ini
# 语音模式：分布式（AI 盒子做语音）
SPEECH_MODE=distributed

# 分布式服务端监听（PC 做 TCP 服务端）
DISTRIBUTED_LISTEN_HOST=0.0.0.0
DISTRIBUTED_LISTEN_PORT=8766

# AI 盒子地址（状态展示用，盒子主动连 PC）
AI_BOX_HOST=192.168.1.101            # ← 盒子的实际 IP

# 硬件地址（上机时改回真实 IP）
ROBOT_HOST=192.168.1.152             # AUBO 机械臂 IP
ROBOT_PORT=8888
VISION_HOST=192.168.1.151            # VisionMaster IP
VISION_PORT=8000

# 视觉后端
VISION_BACKEND=opencv                # 或 vm
VM_PROTOCOL=v2
VISION_CAPTURE_CMD=CAPTURE

# 图片保存目录（CAPTURE 拍照后存这里）
IMAGE_DIR=./data/images

# 日志采集（盒子日志推送到此端口）
LOG_INGEST_HOST=0.0.0.0
LOG_INGEST_PORT=8081
```

PC 端防火墙需放行以下端口：
- `8766`（分布式 TCP，盒子连此端口）
- `8080`（Web GUI）
- `8081`（日志采集，可选）

```powershell
New-NetFirewallRule -DisplayName "AI Box Speech" -Direction Inbound -Protocol TCP -LocalPort 8766 -Action Allow
New-NetFirewallRule -DisplayName "Agent Web GUI" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow
New-NetFirewallRule -DisplayName "Log Ingest" -Direction Inbound -Protocol TCP -LocalPort 8081 -Action Allow
```

---

## 冒烟联调（无真实硬件）

没有真实机械臂和 VisionMaster 时，用冒烟服务在 PC 本机模拟。

### 启动冒烟服务

```powershell
# VM 冒烟服务（TCP 8000 + HTTP 9090），模拟相机拍照
uv run embodied-agent debug vm --host 127.0.0.1 --port 8000 --backend opencv

# AUBO 冒烟服务（TCP 8888 + HTTP 9091），模拟机械臂
uv run embodied-agent debug robot --host 127.0.0.1 --port 8888
```

### 修改 .env 指向冒烟

```ini
ROBOT_HOST=127.0.0.1
VISION_HOST=127.0.0.1
```

### 准备测试图片

把任务卡照片放到冒烟服务的场景池目录：

```
tools/vm_smoke_server/data/smoke_images/
├── scene_obs/              # 任务一拍照位
│   └── taskcard1.jpg       # 场景识别任务卡
├── task_card_obs/          # 任务二拍照位
│   └── taskcard2.jpg       # 装配任务卡
```

或通过 HTTP 控制页（`http://127.0.0.1:9090`）上传自定义图片：
1. 点"打开文件夹"选中任务卡照片
2. 提交后切到自定义模式
3. CAPTURE 必出该张图

### 抬高 waypoints.json

冒烟服务有 Z 轴下限保护（`Z_LOWER_M=0.22`），`waypoints.json` 里 z=0 的位姿会越界。把所有拍照位的 z 抬到 0.30 以上：

```json
{
  "scene_obs": { "x": 0.30, "y": -0.20, "z": 0.30, "qw": 1.0, ... },
  "task_card_obs": { "x": 0.30, "y": -0.20, "z": 0.30, "qw": 1.0, ... }
}
```

### 启动 serve 并测试

```powershell
uv run embodied-agent serve
```

---

## 故障排查

### 1. 盒子连不上 PC

**现象**：盒子日志反复 `连接 PC 失败` 或一直重连。

**排查**：
```bash
# 盒子上确认网络
ping <PC-IP>
nc -zv <PC-IP> 8766
```
- ping 不通 → 检查交换机、网线、IP 网段
- ping 通但 nc 失败 → PC 防火墙没放行 8766，或 PC 端 `serve` 没启动

### 2. 语音模块初始化失败

**现象**：`语音模块初始化失败，退出`。

**排查**：看具体错误行：
- `未找到 aubo_app` → 确认 `~/aubo_dev/aubo_app/adapters/speech/vad.py` 存在
- `VAD 模型缺失` → 确认 `silero_vad.onnx` 在 `~/aubo_dev/aubo_app/adapters/speech/resources/` 下
- `ASR 模型目录缺失` → 确认 `~/MODELS/asr/` 下有 4 个文件（conv_frontend.onnx、encoder.int8.onnx、decoder.int8.onnx、tokenizer/）
- `ASR 引擎初始化失败` → sherpa-onnx 版本不对或 onnxruntime 缺失
- `TTS 初始化失败` → Piper TTS 模型缺失或 `tts_backends` 导入失败
- `TTS 播报失败: piper is not installed` → `piper-tts` Python 包未安装，重新运行 `setup.sh` 或手动 `pip install piper-tts`

### 3. TTS 播报到一半停止

**现象**：盒子收到 `speak_text` 后播报中途停止，PC 端 30 秒超时。

**排查**：
- 盒子端是否有多个 `ai_box_client` 进程在跑（`ps aux | grep ai_box`），多个进程会抢音频设备，杀掉多余的
- Piper TTS 对超长文本可能截断，检查 `ai_box_client.py` 里 `speak_text` 的 500 字限制
- `SubprocessAudioPlayer` 调的播放器（aplay/ffmpeg）是否正常

### 4. 喊唤醒词没反应

**现象**：喊"小具同学"后盒子没有任何反应。

**排查**：
```bash
# 确认麦克风可用
arecord -l
arecord -d 3 /tmp/test.wav
aplay /tmp/test.wav
```
- 如果录不到声音 → 麦克风没接好或 ALSA 没识别
- 如果能录到但识别不出 → VAD 阈值太高（调低 `AI_BOX_VAD_THRESHOLD` 到 0.2），或 ASR 模型不对
- TTS 播报时麦克风收到回声 → 盒子需要加回声抑制（当前代码未实现）

### 5. 意图判断为 unknown

**现象**：说了"执行任务一"但盒子回"没有听清，请再说一遍"。

**排查**：
- ASR 识别结果是否正确（看盒子日志 `识别指令: xxx`）
- 如果识别对了但意图判断 unknown → 大模型 API 不通或 prompt 不匹配，检查 PC 端 `AI_API_KEY` 和 `AI_BASE_URL`

### 6. CAPTURE 拍照失败

**现象**：PC 端 `capture_task_card` 返回空或 `FAILED`。

**排查**：
- VM 冒烟服务是否在跑（`Get-NetTCPConnection -LocalPort 8000`）
- 场景池目录是否有图片（`tools/vm_smoke_server/data/smoke_images/scene_obs/`）
- 自定义模式是否图片已发完（点"重头开始"重置指针）

### 7. 机械臂越界

**现象**：`move_to_error: ValueError: 越界：Z 0.000 低于下限 0.22m`。

**排查**：`data/waypoints.json` 里对应点位的 z 值是否为 0，抬到 0.30 以上。

---

## 完全卸载

```bash
# 1. 停止并禁用服务
systemctl --user stop ai-box-client
systemctl --user disable ai-box-client

# 2. 删除 systemd 单元
rm ~/.config/systemd/user/ai-box-client.service
systemctl --user daemon-reload

# 3. 删除安装目录
rm -rf ~/ai_box_dist
rm -rf ~/aubo_dev
rm -rf ~/MODELS
rm -rf ~/assets

# 4. 关闭 linger
sudo loginctl disable-linger $USER
```

---

## 附：项目文件结构说明

```
Embodied-Intelligence/
├── src/embodied_agent/          # PC 主控源码
│   ├── agent/                   # 状态机 + 任务对象
│   ├── ai/                      # 大模型客户端
│   ├── robot/                   # 机械臂服务
│   ├── vision/                  # 视觉服务（VM/OpenCV）
│   ├── speech/                  # 旧架构语音客户端（local 模式用）
│   ├── distributed/             # 分布式服务端（PC 端，对接 AI 盒子）
│   ├── calibration/             # 标定服务
│   ├── gui/                     # Web GUI（FastAPI + Vue）
│   └── config.py                # 配置（从 .env 加载）
├── deploy/linux/
│   ├── ai_box_dist/             # AI 盒子端客户端（分布式架构，本文档対象）
│   ├── bridge_dist/             # 旧架构 bridge（EAI_BOX 只做音频采集）
│   └── remote_deploy.py         # 一键远程部署脚本（旧架构用）
├── tools/
│   ├── vm_smoke_server/         # VisionMaster 冒烟服务（模拟相机）
│   └── aubo_smoke_server/       # AUBO 冒烟服务（模拟机械臂）
├── assets/speech/               # 预合成提示音 WAV 文件
├── data/
│   ├── images/                  # CAPTURE 拍照存图目录
│   ├── waypoints.json           # 机械臂点位（上机前需示教）
│   └── logs/                    # 运行日志
├── tests/                       # 测试
├── docs/                        # 文档
│   ├── design/                  # 设计文档
│   └── devlog/                  # 开发日志
├── hardware_refs/               # 硬件参考资料（AUBO/VisionMaster 手册）
├── .env                         # PC 端环境配置
├── pyproject.toml               # Python 项目配置（uv 管理）
└── AGENTS.md                    # AI 开发指南
```
