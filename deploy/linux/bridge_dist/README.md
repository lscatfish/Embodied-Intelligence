# EAI_BOX 音频桥接包（bridge_dist）

独立部署包：只负责**麦克风采集 → WebSocket → PC**，以及 **PC 音频 → 本地 `aplay` 播放**。
不含任何推理库，不要把它换成整个项目目录。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `eai_bridge.py` | 入口：WebSocket 客户端 + 采集/播放调度 |
| `audio_io.py` | `sounddevice` 录音、WAV 缓存、`aplay` 播放 |
| `config.py` | 环境变量配置（前缀 `AUBO_SPEECH_`） |
| `protocol.py` | 与 PC 服务约定的控制帧模型 |
| `requirements.txt` | 仅桥接依赖（sounddevice/websockets/numpy/loguru/pydantic） |
| `setup.sh` | 创建 Python 3.10 venv 并安装依赖 |
| `start.sh` / `stop.sh` | 前台调试用启动/停止（生产用 systemd，见下） |
| `.env` | 真实配置文件，由 PC 编辑后部署到本目录 |

## 安装步骤

> 推荐：在本机 PC 上用一键脚本完成全部远程安装/运维/卸载，见上级目录
> `../README.md` 的「一键部署」一节（`remote_deploy.py` 或 Web GUI）。以下为手动步骤。

```bash
# 1. 系统依赖（一次性）
sudo apt-get install python3.10-venv libportaudio2 alsa-utils

# 2. 创建 venv 并安装依赖
#    setup.sh 会从 SSH_CONNECTION 自动探测跳板 PC 的 IP 并用其 18080 端口做 pip 代理；
#    也可显式指定：PROXY=http://<PC-IP>:18080 ./setup.sh
./setup.sh

# 3. 配置（手动调试时）
#    正常情况下 .env 已由 PC 传过来；如需手动改，编辑本目录 .env
#    AUBO_SPEECH_BRIDGE_TARGET_HOST 会在部署时被自动 patch 为 PC 当前 IP
```

## 启动方式

调试用（前台，Ctrl+C 停止）：

```bash
./start.sh
./stop.sh
```

生产用（推荐，断 SSH 后存活、开机自启、崩溃自动重启）：systemd 用户服务，
安装步骤见上级目录 `../README.md` 第 8 步。

## 常用命令

```bash
systemctl --user status eai-bridge.service     # 状态
systemctl --user restart eai-bridge.service    # 重启
journalctl --user -u eai-bridge.service -f     # 实时日志
```

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AUBO_SPEECH_BRIDGE_TARGET_HOST` | `192.168.1.153` | **必填**，PC 的 IP（每次网络变化后需更新） |
| `AUBO_SPEECH_PC_HTTP_PORT` | `9765` | PC 服务端口（HTTP/WS 同端口） |
| `AUBO_SPEECH_LOG_INGEST_PORT` | `8081` | PC 日志推送接收端口（bridge 把日志推到此前端日志查看器） |
| `AUBO_SPEECH_SAMPLE_RATE` | `16000` | 采样率 |
| `AUBO_SPEECH_BRIDGE_CHUNK_MS` | `100` | 每帧发送时长（1600 采样点） |

## 注意

- `venv/`、`logs/`、`*.pid` 均为本地生成，不要提交 Git；`.env` 由 PC 端编辑并随部署同步到盒子。
- 播放依赖 ALSA `aplay`，无声卡/权限问题时先手动 `aplay some.wav` 验证。
- bridge 运行时会通过 WS 把自身日志推送到 PC 的 `AUBO_SPEECH_LOG_INGEST_PORT`（默认 8081），
  供前端日志查看器实时展示；PC 端需放行该端口。推送断线自动重连，本地 stderr/journald 仍保留兜底。
- **bridge 与 speech 两语音服务互斥**（issue #237）：`eai-bridge.service` 与 `eai-speech.service`
  同时运行会抢同一麦克风/喇叭。unit 模板已声明 `Conflicts=eai-speech.service`，部署/启动 bridge 服务
  前会自动停用对端 speech 服务；对端未安装/未运行不阻塞。互斥修复生效前需重新部署 bridge 包或
  在部署面板手动停止 speech。
