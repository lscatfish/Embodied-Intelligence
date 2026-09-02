# deploy/ 模块指南

本目录存放部署到 EAI_BOX（远程 Linux 音频盒子）的产物与部署脚本。

## 目录地图

```
deploy/
└── linux/
    ├── bridge_dist/        # EAI_BOX 音频桥接自包含包（PC 端推理的音频桥，实际传输到盒子的产物）
    │   ├── eai_bridge.py   # 入口：WebSocket 客户端 + 采集/播放调度
    │   ├── audio_io.py     # sounddevice 录音、WAV 缓存、aplay 播放
    │   ├── config.py       # 环境变量配置（前缀 AUBO_SPEECH_）
    │   ├── protocol.py     # 与 PC 服务约定的控制帧模型
    │   ├── requirements.txt / setup.sh / start.sh / stop.sh / README.md
    │   └── .env            # 真实配置，由 PC 端编辑并随部署同步到盒子
    ├── speech_dist/        # EAI_BOX 盒子端推理完整语音服务（语音全链路在盒子 CPU 运行）
    │   ├── box_service.py  # 盒端入口：HTTP/WS 服务 + 推理调度（盒端专有，无 src 对应）
    │   ├── pc_service.py   # PC 端语音服务同源铺平拷贝（PC 端推理时盒端不启此服务）
    │   ├── audio_io.py / vad.py / session.py / config.py / protocol.py
    │   ├── playback.py     # 盒端本地播放（盒端专有）
    │   ├── log_push.py     # eai_bridge._WsLogPushSink 的同源铺平拷贝（推 PC ingest 端口）
    │   ├── engines/        # base / kws_wakeup / piper_tts / qwen3_asr / azure_wakeup
    │   └── requirements.txt / setup.sh / start.sh / stop.sh / .env / README.md
    ├── remote_deploy.py    # 一键 SSH 部署/运维/卸载：deploy/status/logs/start/stop/restart/uninstall，--package 选 bridge|speech（默认 bridge）；deploy 编排与 GUI 部署器对齐（issue #1294，不并类）：强制 PC 代理（自动拉起/自动关）、互斥停对端、linger 验证、PC 侧 /health 探测、传输条目与 CRLF→LF 复用 eai_deploy 单一来源
    └── README.md           # 完整部署指南（场景 A/B、systemd、故障排查）
```

## 关键约定：自包含包双份维护

- `bridge_dist/`、`speech_dist/` 是**自包含包**，与 `src/embodied_agent/speech/` **手工双份维护**：src 侧是开发主，副本仅把 import 从 `embodied_agent.speech.X` 改为顶层 `X`（去子包铺平）。**没有自动同步脚本**，改 `src/embodied_agent/speech/` 对应文件必须同 PR 手工同步。
- 同步文件清单以 `src/embodied_agent/speech/AGENTS.md`「关键约定 → 改代码必须同步部署包」为唯一清单：bridge_dist 同步 `eai_bridge.py` / `audio_io.py` / `config.py` / `protocol.py`；speech_dist 同步 `pc/pc_service.py` / `pc/session.py` / `pc/vad.py`（去子包铺平）与 `config.py` / `protocol.py` / `audio_io.py` / `engines/*.py`。
- 盒端专有文件（无 src 对应）：`box_service.py`、`playback.py`；`speech_dist/pc_service.py` 构造签名在 WS 桥接发送路径上与 src 显式分叉（盒端无 WS 桥接、本地 aplay 播放，传输层差异，非漏同步）。
- `speech_dist/log_push.py`（= `eai_bridge.py::_WsLogPushSink` 铺平拷贝）与 `bridge_dist/eai_bridge.py` 内联 `_WsLogPushSink` 的退避节拍内联展开，须与 `speech/backoff.py::Backoff` 默认值（1.0 起步、翻倍、10.0 封顶）人工对齐。
- src 与部署包副本共用的公开接口面描述见 `speech/AGENTS.md`「公开接口面」。
- `bridge_dist/` 只依赖 sounddevice、websockets、numpy、loguru、pydantic、pydantic-settings，不含任何推理库；不把项目依赖塞进它的 requirements.txt。
- 部署只传自包含包（`remote_deploy.py deploy --package bridge|speech` 或 Web GUI 一键部署 `POST /api/eai_box/deploy`），不传整个项目。

## 注意事项

- 部署产物勿随手改：bridge_dist 的改动应与 src 侧同源同因，改完跑 `uv run pytest tests/embodied_agent/deploy tests/embodied_agent/speech -v`。
- `bridge_dist/.env` 由 PC 端（Web GUI `/api/eai_box/env`）编辑并随部署同步；`venv/`、`logs/`、`*.pid` 为盒端本地生成，不提交 Git。
- 部署细节（一键命令、代理、systemd、故障排查）一律以 [linux/README.md](linux/README.md) 为准。
