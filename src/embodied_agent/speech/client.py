"""Agent 端语音交互客户端。连接 PC 语音服务的 /v1/events 和 /v1/tts。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from pathlib import Path

import httpx
import websockets


class SpeechClient:
    """Agent 端的语音交互客户端。

    连接 PC 语音服务（FastAPI）的 WebSocket 事件流和 HTTP TTS 接口。
    语音服务本身已实现，此类只是 Agent 的调用入口。
    """

    def __init__(self, base_url: str = "http://127.0.0.1:8765", assets_dir: str = "./assets/speech"):
        self._base_url = base_url.rstrip("/")
        self._assets_dir = Path(assets_dir)
        self._ws = None
        self._listen_task: asyncio.Task | None = None
        self._connected = False

        self._wakeup_callbacks: list[Callable] = []
        self._asr_callbacks: list[Callable[[str], None]] = []
        self._tts_finished_callbacks: list[Callable] = []

        self._asr_event = asyncio.Event()
        self._asr_text: str | None = None
        self._tts_event = asyncio.Event()

    # ─── 连接 ───

    async def connect(self) -> bool:
        """连接 /v1/events WebSocket，开始监听事件。

        语音为可选服务：连接失败（服务未启动、握手被关等）返回 False，
        不抛异常，避免拖垮整个 Agent。文字指令仍可在无语音时使用。
        """
        ws_url = self._base_url.replace("http://", "ws://").replace("https://", "wss://") + "/v1/events"
        try:
            self._ws = await websockets.connect(ws_url)
            self._connected = True
            self._listen_task = asyncio.create_task(self._listen())
            return True
        except (OSError, EOFError, asyncio.TimeoutError, websockets.exceptions.WebSocketException):
            self._connected = False
            return False

    async def disconnect(self) -> None:
        """断开连接。"""
        self._connected = False
        if self._listen_task:
            self._listen_task.cancel()
            self._listen_task = None
        if self._ws:
            await self._ws.close()
            self._ws = None

    @property
    def is_connected(self) -> bool:
        return self._connected

    # ─── 输出（让机器人说话） ───

    async def speak(self, text: str) -> None:
        """POST /v1/tts，让机器人播报文本。"""
        self._tts_event.clear()
        async with httpx.AsyncClient(timeout=30.0) as client:
            await client.post(
                f"{self._base_url}/v1/tts",
                json={
                    "request_id": str(uuid.uuid4()),
                    "text": text,
                    "backend": "piper",
                    "voice": "default",
                    "interrupt_policy": "cancel_on_wakeup",
                },
            )

    async def speak_file(self, wav_path: str) -> None:
        """播放预合成的 WAV 文件（通过 TTS 接口发送文件路径标记）。

        语音服务端识别 .wav 后缀时直接播放文件，不走合成。
        """
        self._tts_event.clear()
        async with httpx.AsyncClient(timeout=30.0) as client:
            await client.post(
                f"{self._base_url}/v1/tts",
                json={
                    "request_id": str(uuid.uuid4()),
                    "text": f"__file__:{wav_path}",
                    "backend": "piper",
                    "voice": "default",
                    "interrupt_policy": "cancel_on_wakeup",
                },
            )

    async def cancel_speak(self) -> None:
        """打断当前播报。"""
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"{self._base_url}/v1/tts/cancel",
                json={"request_id": str(uuid.uuid4()), "cancel_source": "agent"},
            )

    # ─── 输入（监听事件） ───

    def on_wakeup(self, callback: Callable) -> None:
        """注册唤醒回调。"""
        self._wakeup_callbacks.append(callback)

    def on_asr_result(self, callback: Callable[[str], None]) -> None:
        """注册 ASR 结果回调。"""
        self._asr_callbacks.append(callback)

    def on_tts_finished(self, callback: Callable) -> None:
        """注册播报完成回调。"""
        self._tts_finished_callbacks.append(callback)

    # ─── 等待 ───

    async def wait_for_asr(self, timeout: float = 30.0) -> str | None:
        """等待下一次 ASR 结果。超时返回 None。"""
        self._asr_event.clear()
        self._asr_text = None
        try:
            await asyncio.wait_for(self._asr_event.wait(), timeout=timeout)
            return self._asr_text
        except asyncio.TimeoutError:
            return None

    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool:
        """等待当前播报完成。"""
        try:
            await asyncio.wait_for(self._tts_event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    # ─── 内部 ───

    async def _listen(self) -> None:
        """持续监听 WebSocket 事件并分发。"""
        assert self._ws is not None
        try:
            async for raw in self._ws:
                data = json.loads(raw)
                event_type = data.get("event", "")
                if event_type == "wakeup.detected":
                    for cb in self._wakeup_callbacks:
                        result = cb()
                        if asyncio.iscoroutine(result):
                            await result
                elif event_type == "asr.final":
                    text = data.get("text", "")
                    self._asr_text = text
                    self._asr_event.set()
                    for cb in self._asr_callbacks:
                        result = cb(text)
                        if asyncio.iscoroutine(result):
                            await result
                elif event_type == "tts.finished":
                    self._tts_event.set()
                    for cb in self._tts_finished_callbacks:
                        result = cb()
                        if asyncio.iscoroutine(result):
                            await result
                elif event_type == "tts.cancelled":
                    self._tts_event.set()
        except websockets.ConnectionClosed:
            self._connected = False
        except asyncio.CancelledError:
            pass
