# deploy/ 模块指南

本目录存放部署到 EAI_BOX（远程 Linux 音频盒子）的产物与部署脚本。

## 目录地图

```
deploy/
└── linux/
    ├── bridge_dist/        # EAI_BOX 音频桥接自包含包（实际传输到盒子的产物）
    │   ├── eai_bridge.py   # 入口：WebSocket 客户端 + 采集/播放调度
    │   ├── audio_io.py     # sounddevice 录音、WAV 缓存、aplay 播放
    │   ├── config.py       # 环境变量配置（前缀 AUBO_SPEECH_）
    │   ├── protocol.py     # 与 PC 服务约定的控制帧模型
    │   ├── requirements.txt / setup.sh / start.sh / stop.sh
    │   └── .env            # 真实配置，由 PC 端编辑并随部署同步到盒子
    ├── remote_deploy.py    # 一键 SSH 部署/运维/卸载（status/logs/restart/uninstall）
    └── README.md           # 完整部署指南（场景 A/B、systemd、故障排查）
```

## 关键约定：bridge_dist 双份维护

`bridge_dist/` 是**自包含包**（只依赖 sounddevice + websockets，不含任何推理库），
与 `src/embodied_agent/speech/` 下的同名模块（`eai_bridge.py`/`audio_io.py`/`config.py`/`protocol.py`）
是**手工双份维护**关系：src 侧是开发主，bridge_dist 副本仅把 import 从
`embodied_agent.speech.X` 改为顶层 `X`。**没有自动生成/同步脚本**，
改 `src/embodied_agent/speech/eai_bridge.py` 等必须手工同步此目录。

部署只传 `bridge_dist/`，不传整个项目（`remote_deploy.py deploy` 或 Web GUI 一键部署）。

## 注意事项

- 部署产物勿随手改：bridge_dist 的改动应与 src 侧同源同因，改完跑 `uv run pytest tests/deploy tests/speech -v`。
- `bridge_dist/.env` 由 PC 端（Web GUI `/api/eai_box/env`）编辑并随部署同步；`venv/`、`logs/`、`*.pid` 为本地生成，不提交 Git。
- 部署细节（一键命令、代理、systemd、故障排查）一律以 [linux/README.md](linux/README.md) 为准。
