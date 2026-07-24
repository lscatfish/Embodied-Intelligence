# speech_mock

模拟 EAI_BOX 语音服务（HTTP + WebSocket），供 Agent 语音链路联调。

## 基本信息

- 创建时间：2026-07-23
- 创建人：lscatfish（feat: 实现 Agent 系统核心模块）
- 维护人：lscatfish（2026-07-24 适配异步新架构）

## 功能

- FastAPI 服务，监听 8765 端口
- `GET /health`：健康检查，返回 ready 状态
- `POST /v1/asr`：模拟 ASR，延迟 2s 后通过 WebSocket 推送识别结果（"启动装配任务"）
- `POST /v1/tts`：模拟 TTS，延迟后推送 tts.done 事件
- `WS /v1/events`：事件推送通道（wakeup/asr.final/tts.done）
- 支持命令行参数指定端口

## 用法

```bash
uv run uvicorn tools.speech_mock.main:app --host 0.0.0.0 --port 8765
```

## 依赖

fastapi, uvicorn（`uv sync --extra speech --extra dev`）
