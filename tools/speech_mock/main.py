# SPDX-License-Identifier: Apache-2.0
"""模拟 EAI_BOX 语音服务（HTTP + WebSocket）。

Agent 作为客户端连接本服务。
提供 /health、/v1/asr、/v1/tts、/v1/events 端点。

用法：
    python tools/mock/speech_server.py [--port 9765]

依赖：fastapi, uvicorn, websockets（已在 speech-pc extra 中）
"""

import argparse
import asyncio
import json
import uuid
from contextlib import asynccontextmanager

from embodied_agent.net.speech_endpoints import SPEECH_HTTP_PORT

try:
    import uvicorn
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect
    from fastapi.responses import JSONResponse
except ImportError:
    print("[Speech Mock] 需要安装 fastapi 和 uvicorn: uv sync --extra speech --extra dev")
    raise SystemExit(1)


connected_websockets: list[WebSocket] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("[Speech Mock] EAI_BOX 语音模拟服务已启动")
    yield
    print("[Speech Mock] 服务已停止")


app = FastAPI(title="Mock EAI_BOX Speech Service", lifespan=lifespan)


@app.get("/health")
async def health():
    return JSONResponse(
        {
            "ready": True,
            "service": "mock-speech",
            "version": "0.1.0",
            "provider": "mock",
        }
    )


@app.post("/v1/asr")
async def start_asr():
    """模拟 ASR：延迟后通过 events 推送识别结果。"""
    session_id = str(uuid.uuid4())[:8]

    async def delayed_result():
        await asyncio.sleep(2.0)
        event = {
            "event": "asr.final",
            "session_id": session_id,
            "text": "启动装配任务",
            "input_mode": "live_capture",
            "record_seconds": 2.0,
            "sample_rate": 16000,
        }
        await broadcast_event(event)

    asyncio.create_task(delayed_result())
    return JSONResponse({"status": "ok", "session_id": session_id})


@app.post("/v1/tts")
async def tts(request: dict = None):
    """模拟 TTS：推送 started → finished 事件（session_id 回显请求方 request_id）。"""
    session_id = (request or {}).get("request_id") or str(uuid.uuid4())[:8]
    text = (request or {}).get("text", "模拟播报")

    async def tts_lifecycle():
        await broadcast_event(
            {
                "event": "tts.started",
                "session_id": session_id,
                "text": text,
                "backend": "mock",
            }
        )
        await asyncio.sleep(1.5)
        await broadcast_event(
            {
                "event": "tts.finished",
                "session_id": session_id,
                "text": text,
                "backend": "mock",
                "duration_ms": 1500,
            }
        )

    asyncio.create_task(tts_lifecycle())
    return JSONResponse({"status": "ok", "session_id": session_id})


@app.post("/v1/tts/cancel")
async def tts_cancel():
    return JSONResponse({"status": "ok"})


@app.websocket("/v1/events")
async def events_ws(ws: WebSocket):
    """WebSocket 事件推送端点。"""
    await ws.accept()
    connected_websockets.append(ws)
    print(f"[Speech Mock] Events WebSocket 已连接 (当前 {len(connected_websockets)} 个)")

    # 连接后立即推送一个 wakeup 事件（模拟唤醒）
    await asyncio.sleep(1.0)
    await ws.send_json(
        {
            "event": "wakeup.detected",
            "session_id": str(uuid.uuid4())[:8],
            "wakeup_source": "mock",
        }
    )

    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        connected_websockets.remove(ws)
        print(f"[Speech Mock] Events WebSocket 断开 (剩余 {len(connected_websockets)} 个)")


@app.websocket("/v1/audio")
async def audio_ws(ws: WebSocket):
    """模拟音频流端点（接收 PCM，不处理）。"""
    await ws.accept()
    print("[Speech Mock] Audio WebSocket 已连接")
    try:
        while True:
            await ws.receive()
    except WebSocketDisconnect:
        pass
    finally:
        print("[Speech Mock] Audio WebSocket 断开")


async def broadcast_event(event: dict) -> None:
    """向所有已连接的 events WebSocket 广播事件。"""
    data = json.dumps(event, ensure_ascii=False)
    for ws in list(connected_websockets):
        try:
            await ws.send_text(data)
        except Exception:
            connected_websockets.remove(ws)


def main() -> None:
    parser = argparse.ArgumentParser(description="模拟 EAI_BOX 语音服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=SPEECH_HTTP_PORT)
    args = parser.parse_args()
    print(f"[Speech Mock] 监听 {args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
