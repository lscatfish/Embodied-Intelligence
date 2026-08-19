"""SpeechClient 断线自动重连测试（轻量、不依赖真实网络/等待）。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from embodied_agent.speech.client import SpeechClient


class FakeWS:
    """伪 WebSocket，支持 async for 和 close。"""

    def __init__(self, messages=None):
        self.messages = list(messages or [])
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.messages:
            raise StopAsyncIteration
        return self.messages.pop(0)

    async def close(self):
        self.closed = True


@pytest.fixture
def client():
    c = SpeechClient(base_url="http://127.0.0.1:8765")
    # 让 Event.wait 立即返回，避免测试里等待真实退避时间
    c._stop_event.wait = AsyncMock(return_value=None)
    return c


@pytest.mark.asyncio
async def test_connect_starts_reconnect_loop_on_failure(client):
    """首次连接失败时也应启动后台重连任务。"""
    with patch.object(client, "_connect_once", return_value=False):
        ok = await client.connect()
    assert ok is False
    assert client._reconnect_task is not None
    client._stop_event.set()
    await client.disconnect()


@pytest.mark.asyncio
async def test_reconnect_loop_retries_until_success(client):
    """后台重连循环在失败后继续尝试，直到成功。"""
    callbacks = []

    def on_change(connected):
        callbacks.append(connected)
        if connected:
            # 连接成功后立即停止重连循环，避免测试里无限循环
            client._stop_event.set()

    client.on_connection_change(on_change)

    outcomes = [False, False, True]

    async def fake_once():
        ok = outcomes.pop(0)
        if ok:
            client._set_connected(True)
        return ok

    with patch.object(client, "_connect_once", new=fake_once):
        await client.connect()
        for _ in range(5):
            await asyncio.sleep(0)

    assert client.is_connected is True
    assert True in callbacks
    await client.disconnect()


@pytest.mark.asyncio
async def test_listen_marks_disconnected_on_close(client):
    """WebSocket 正常结束后 _connected 应置为 False。"""
    client._ws = FakeWS([])
    await client._listen(client._ws)
    assert client.is_connected is False


@pytest.mark.asyncio
async def test_speak_does_not_raise_when_service_down(client):
    """语音服务未连接时 speak 不应抛未处理异常，避免拖垮 Agent。"""
    with patch("embodied_agent.speech.client.httpx.AsyncClient.post", side_effect=httpx.ConnectError("connect error")):
        await client.speak("hello")
    # _tts_event 应被设置，wait_for_tts_done 不会永久阻塞
    assert client._tts_event.is_set()


@pytest.mark.asyncio
async def test_callback_dispatched_on_asr_event(client):
    """收到 asr.final 事件后回调应被调用。"""
    import asyncio

    received = []

    def cb(text):
        received.append(text)

    client.on_asr_result(cb)

    dispatch = asyncio.create_task(client._dispatch_loop())
    client._ws = FakeWS(['{"event": "asr.final", "text": "开始任务一"}'])
    await client._listen(client._ws)
    # 等 dispatcher 消费完队列
    for _ in range(100):
        if received:
            break
        await asyncio.sleep(0.01)
    dispatch.cancel()

    assert received == ["开始任务一"]


# ─── tts.finished 按 request_id 精确匹配 ───


@pytest.mark.asyncio
async def test_tts_finished_matches_request_id(client):
    """session_id 匹配本次 request_id 才置位事件；迟到的上一段 finished 不算。"""
    client._tts_request_id = "req-current"
    client._tts_event.clear()
    client._ws = FakeWS(
        [
            '{"event": "tts.finished", "session_id": "req-stale"}',  # 上一段迟到的 → 忽略
            '{"event": "tts.finished", "session_id": "req-current"}',  # 本次的 → 置位
        ]
    )
    await client._listen(client._ws)
    assert client._tts_event.is_set()


@pytest.mark.asyncio
async def test_tts_finished_stale_does_not_unblock(client):
    """只有迟到的 finished 时，wait_for_tts_done 不应被解开。"""
    client._tts_request_id = "req-current"
    client._tts_event.clear()
    client._ws = FakeWS(['{"event": "tts.finished", "session_id": "req-stale"}'])
    await client._listen(client._ws)
    assert not client._tts_event.is_set()


@pytest.mark.asyncio
async def test_tts_cancelled_always_unblocks(client):
    """tts.cancelled 无条件置位（取消针对当前播报）。"""
    client._tts_request_id = "req-current"
    client._tts_event.clear()
    client._ws = FakeWS(['{"event": "tts.cancelled", "session_id": "whatever"}'])
    await client._listen(client._ws)
    assert client._tts_event.is_set()


@pytest.mark.asyncio
async def test_speak_http_error_does_not_hang(client):
    """TTS 接口返回 4xx/5xx 时不白等：立即置位事件并记录错误。"""
    from unittest.mock import AsyncMock

    fake_resp = httpx.Response(500, text="engine not loaded")
    client._http.post = AsyncMock(return_value=fake_resp)
    await client.speak("hello")
    assert client._tts_event.is_set()
