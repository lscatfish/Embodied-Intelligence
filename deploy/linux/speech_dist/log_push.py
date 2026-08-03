"""盒子端日志推送：把 loguru 日志行经 WS 推到 PC 日志采集端口（source=speech）。

队列 + 独立 sender task，断线指数退避重连（cap 10s），队列满丢弃——
任何情况下都不阻塞语音服务事件循环。
"""

from __future__ import annotations

import asyncio
import json
import queue
from datetime import datetime

try:
    from websockets.asyncio.client import connect
except Exception:  # pragma: no cover - compatibility fallback
    from websockets.legacy.client import connect  # type: ignore[assignment]


class WsLogPushSink:
    """loguru sink：把日志行通过 WS 推到 PC 的日志 ingest 端口。"""

    def __init__(self, host: str, port: int) -> None:
        self._uri = f"ws://{host}:{port}/"
        self._queue: queue.Queue = queue.Queue(maxsize=1000)

    async def start(self) -> None:
        asyncio.create_task(self._sender())

    async def _sender(self) -> None:
        backoff = 1.0
        while True:
            try:
                async with connect(self._uri) as ws:
                    backoff = 1.0
                    while True:
                        try:
                            entry = self._queue.get_nowait()
                        except queue.Empty:
                            await asyncio.sleep(0.1)
                            continue
                        await ws.send(json.dumps(entry, ensure_ascii=False))
            except Exception:  # noqa: BLE001 - 断线重连，不抛
                pass
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10.0)

    def __call__(self, message) -> None:
        record = message.record
        level = record["level"].name.lower()
        if level == "critical":
            level = "error"
        entry = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "level": level,
            "message": str(record["message"]),
            "source": "speech",
        }
        try:
            self._queue.put_nowait(entry)
        except queue.Full:
            pass  # 队列满丢弃，不阻塞音频主循环
