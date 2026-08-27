# SPDX-License-Identifier: Apache-2.0
"""盒子端日志推送：把 loguru 日志行经 WS 推到 PC 日志采集端口（source=speech）。

队列 + 独立 sender task，断线指数退避重连（1s 起步、翻倍、10s 封顶），队列满丢弃——
任何情况下都不阻塞语音服务事件循环。sender 任务持引用、可停止、队列空时事件等待。

与 src/embodied_agent/speech/eai_bridge.py 的 _WsLogPushSink 同源铺平拷贝，
仅 source 字段不同（"speech" vs "eai_box"）。退避参数必须与 src 的
speech/backoff.py Backoff 默认值保持一致——铺平拷贝无法 import src，
参数对齐靠人工核对（issue #420）。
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
        self._new_entry = asyncio.Event()  # 队列非空信号：取代 0.1s 忙轮询
        self._stop_event = asyncio.Event()
        self._sender_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._sender_task = asyncio.create_task(self._sender())

    @property
    def started(self) -> bool:
        """sender 任务是否已启动（start 后为 True，stop 后为 False）。"""
        return self._sender_task is not None

    @property
    def queue_size(self) -> int:
        """日志队列当前积压条数（只读观测）。"""
        return self._queue.qsize()

    async def stop(self) -> None:
        """停止推送循环并等待 sender 退出（进程关停时调用）。"""
        self._stop_event.set()
        self._new_entry.set()  # 唤醒可能在等队列的 sender
        if self._sender_task is not None:
            self._sender_task.cancel()
            try:
                await self._sender_task
            except asyncio.CancelledError:
                pass
            self._sender_task = None

    async def next_entry(self):
        """取下一条日志；队列为空时挂起等新条目或停止信号。"""
        while True:
            try:
                return self._queue.get_nowait()
            except queue.Empty:
                self._new_entry.clear()
                try:
                    # 复查：兜住 Empty 与 clear 之间入队、set 被本次 clear 擦掉的条目（issue #831）
                    return self._queue.get_nowait()
                except queue.Empty:
                    wait_new = asyncio.create_task(self._new_entry.wait())
                    wait_stop = asyncio.create_task(self._stop_event.wait())
                    done, pending = await asyncio.wait({wait_new, wait_stop}, return_when=asyncio.FIRST_COMPLETED)
                    for task in pending:
                        task.cancel()
                    if wait_stop in done:
                        return None

    async def _sender(self) -> None:
        # Backoff 节拍（1.0 起步、翻倍、10.0 封顶）的内联展开，与 src Backoff 对齐
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with connect(self._uri) as ws:
                    backoff = 1.0
                    while not self._stop_event.is_set():
                        entry = await self.next_entry()
                        if entry is None:
                            break
                        await ws.send(json.dumps(entry, ensure_ascii=False))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 断线重连，不抛
                pass
            # 退避等待可被停止信号打断
            wait_backoff = asyncio.create_task(asyncio.sleep(backoff))
            wait_stop = asyncio.create_task(self._stop_event.wait())
            _, pending = await asyncio.wait({wait_backoff, wait_stop}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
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
            self._new_entry.set()  # 唤醒等待中的 sender
        except queue.Full:
            pass  # 队列满丢弃，不阻塞音频主循环
