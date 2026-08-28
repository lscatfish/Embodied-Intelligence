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
    │   ├── requirements.txt / setup.sh / start.sh / stop.sh
    │   └── .env            # 真实配置，由 PC 端编辑并随部署同步到盒子
    ├── speech_dist/        # EAI_BOX 盒子端推理完整语音服务（语音全链路在盒子 CPU 运行）
    │   ├── box_service.py  # 盒端入口：HTTP/WS 服务 + 推理调度（盒端专有，无 src 对应）
    │   ├── pc_service.py   # PC 端语音服务同源铺平拷贝（PC 端推理时盒端不启此服务）
    │   ├── audio_io.py / vad.py / session.py / config.py / protocol.py
    │   ├── playback.py     # 盒端本地播放（盒端专有）
    │   ├── log_push.py     # eai_bridge._WsLogPushSink 的同源铺平拷贝（推 PC ingest 端口）
    │   ├── engines/        # base / kws_wakeup / piper_tts / qwen3_asr / azure_wakeup
    │   ├── requirements.txt / setup.sh / start.sh / stop.sh / .env / README.md
    ├── remote_deploy.py    # 一键 SSH 部署/运维/卸载（status/logs/restart/uninstall，--package 选 bridge/speech）
    └── README.md           # 完整部署指南（场景 A/B、systemd、故障排查）
```

> 与 `src/embodied_agent/speech/` 的同步纪律见 `speech/AGENTS.md`「改代码必须同步部署包」：`bridge_dist/` 铺平拷贝 `eai_bridge.py` / `audio_io.py` / `config.py` / `protocol.py`（均在 src 顶层路径）；`speech_dist/` 铺平拷贝 `pc/pc_service.py`、`pc/session.py`、`pc/vad.py`（去子包铺平，src 侧已收编 `pc/` 子包，issue #936）与 `config.py` / `protocol.py` / `audio_io.py` / `engines/*.py`（`box_service.py`、`playback.py` 盒端专有；`log_push.py` 退避参数须与 `backoff.py::Backoff` 默认值人工对齐，issue #420）。`bridge_dist/eai_bridge.py` 内联的 `_WsLogPushSink` 同款内联退避对齐（去 0.1s 忙轮询、`started`/`next_entry()`/`stop()` 生命周期，issue #800）。插拔化公开面（只读快照/公开方法，issue #790）随同步纪律一并铺平到副本——`speech/AGENTS.md`「公开接口面」一节为 src 与副本共用的公开契约描述。

## 关键约定：bridge_dist 双份维护

`bridge_dist/` 是**自包含包**（只依赖 sounddevice、websockets、numpy、loguru、pydantic、pydantic-settings，不含任何推理库），
与 `src/embodied_agent/speech/` 下的同名模块（`eai_bridge.py`/`audio_io.py`/`config.py`/`protocol.py`）
是**手工双份维护**关系：src 侧是开发主，bridge_dist 副本仅把 import 从
`embodied_agent.speech.X` 改为顶层 `X`。**没有自动生成/同步脚本**，
改 `src/embodied_agent/speech/eai_bridge.py` 等必须手工同步此目录。

部署只传自包含包（`remote_deploy.py deploy --package bridge|speech` 或 Web GUI 一键部署），不传整个项目。

## 注意事项

- 部署产物勿随手改：bridge_dist 的改动应与 src 侧同源同因，改完跑 `uv run pytest tests/embodied_agent/deploy tests/embodied_agent/speech -v`。
- `bridge_dist/.env` 由 PC 端（Web GUI `/api/eai_box/env`）编辑并随部署同步；`venv/`、`logs/`、`*.pid` 为本地生成，不提交 Git。
- 部署细节（一键命令、代理、systemd、故障排查）一律以 [linux/README.md](linux/README.md) 为准。
