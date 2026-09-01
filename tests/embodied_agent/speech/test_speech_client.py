# SPDX-License-Identifier: Apache-2.0
"""SpeechClient 断线自动重连测试（轻量、不依赖真实网络/等待）。

断言只走公开接口（connect/disconnect/connect_once/listen/dispatch_loop/set_connected/
base_url/ws/reconnect_pending/is_connected/tts_event/tts_request_id，issue #790 波 1）。
伪 WebSocket 只伪造 I/O 边界，测试不读写生产对象私有状态。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from embodied_agent.speech.client.client import SpeechClient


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
    # reconnect_backoff_s=0：重连退避等待立即返回，测试不等真实指数退避
    c = SpeechClient(base_url="http://127.0.0.1:8765", reconnect_backoff_s=0)
    return c


@pytest.mark.asyncio
async def test_connect_starts_reconnect_loop_on_failure(client):
    """首次连接失败时也应启动后台重连任务。"""
    with patch.object(client, "connect_once", return_value=False):
        ok = await client.connect()
    assert ok is False
    assert client.reconnect_pending is True
    await client.disconnect()


@pytest.mark.asyncio
async def test_reconnect_loop_retries_until_success(client):
    """后台重连循环在失败后继续尝试，直到成功。

    依赖 fixture 注入 reconnect_backoff_s=0：退避等待立即返回，重连循环高频轮询
    （非真实指数退避节拍）；循环由末尾 disconnect() 收口。
    """
    callbacks = []

    def on_change(connected):
        callbacks.append(connected)

    client.on_connection_change(on_change)

    outcomes = [False, False, True]

    async def fake_once():
        ok = outcomes.pop(0)
        if ok:
            client.set_connected(True)
        return ok

    with patch.object(client, "connect_once", new=fake_once):
        await client.connect()
        for _ in range(5):
            await asyncio.sleep(0)

    assert client.is_connected is True
    assert True in callbacks
    await client.disconnect()  # 收口：取消后台重连/分发任务


@pytest.mark.asyncio
async def test_listen_marks_disconnected_on_close(client, wait_until):
    """WebSocket 正常结束后 is_connected 应置为 False（经 connect_once 的真实清理路径）。"""
    ws = FakeWS([])
    with patch("embodied_agent.speech.client.client.websockets.connect", AsyncMock(return_value=ws)):
        ok = await client.connect_once()
    assert ok is True
    # connect_once 已启动后台 listen 任务：空队列立即结束 → finally 清理（断线 + 关连接）
    await wait_until(lambda: client.ws is None)
    assert client.is_connected is False
    assert client.ws is None
    assert ws.closed is True


@pytest.mark.asyncio
async def test_speak_does_not_raise_when_service_down(client):
    """语音服务未连接时 speak 不应抛未处理异常，避免拖垮 Agent。"""
    with patch(
        "embodied_agent.speech.client.client.httpx.AsyncClient.post", side_effect=httpx.ConnectError("connect error")
    ):
        await client.speak("hello")
    # tts_event 应被设置，wait_for_tts_done 不会永久阻塞
    assert client.tts_event.is_set()


@pytest.mark.asyncio
async def test_callback_dispatched_on_asr_event(client, wait_until):
    """收到 asr.final 事件后回调应被调用。"""
    received = []

    def cb(text):
        received.append(text)

    client.on_asr_result(cb)

    dispatch = asyncio.create_task(client.dispatch_loop())
    ws = FakeWS(['{"event": "asr.final", "text": "开始任务一"}'])
    await client.listen(ws)
    # 等 dispatcher 消费完队列
    await wait_until(lambda: received)
    dispatch.cancel()

    assert received == ["开始任务一"]


@pytest.mark.asyncio
async def test_asr_failed_dispatches_callback(client, wait_until):
    """收到 asr.failed 事件后 asr_failed 回调被调用（payload 透传事件字段，issue #1058）。"""
    received = []

    def cb(payload):
        received.append(payload)

    client.on_asr_failed(cb)

    dispatch = asyncio.create_task(client.dispatch_loop())
    ws = FakeWS(['{"event": "asr.failed", "error_code": "ASR_ENGINE_UNAVAILABLE", "retryable": true}'])
    await client.listen(ws)
    # 等 dispatcher 消费完队列
    await wait_until(lambda: received)
    dispatch.cancel()

    assert received == [{"event": "asr.failed", "error_code": "ASR_ENGINE_UNAVAILABLE", "retryable": True}]


# ─── tts.finished 按 request_id 精确匹配 ───


@pytest.mark.asyncio
async def test_tts_finished_matches_request_id(client):
    """session_id 匹配本次 request_id 才置位事件；迟到的上一段 finished 不算。"""
    client.tts_request_id = "req-current"
    client.tts_event.clear()
    ws = FakeWS(
        [
            '{"event": "tts.finished", "session_id": "req-stale"}',  # 上一段迟到的 → 忽略
            '{"event": "tts.finished", "session_id": "req-current"}',  # 本次的 → 置位
        ]
    )
    await client.listen(ws)
    assert client.tts_event.is_set()


@pytest.mark.asyncio
async def test_tts_finished_stale_does_not_unblock(client):
    """只有迟到的 finished 时，wait_for_tts_done 不应被解开。"""
    client.tts_request_id = "req-current"
    client.tts_event.clear()
    ws = FakeWS(['{"event": "tts.finished", "session_id": "req-stale"}'])
    await client.listen(ws)
    assert not client.tts_event.is_set()


@pytest.mark.asyncio
async def test_tts_cancelled_always_unblocks(client):
    """tts.cancelled 无条件置位（取消针对当前播报）。"""
    client.tts_request_id = "req-current"
    client.tts_event.clear()
    ws = FakeWS(['{"event": "tts.cancelled", "session_id": "whatever"}'])
    await client.listen(ws)
    assert client.tts_event.is_set()


@pytest.mark.asyncio
async def test_speak_http_error_does_not_hang():
    """TTS 接口返回 4xx/5xx 时不白等：立即置位事件并记录错误（http_client 构造注入）。"""
    fake_resp = httpx.Response(500, text="engine not loaded")
    fake_http = MagicMock()
    fake_http.post = AsyncMock(return_value=fake_resp)
    fake_http.aclose = AsyncMock()
    client = SpeechClient(base_url="http://127.0.0.1:8765", http_client=fake_http)
    await client.speak("hello")
    assert client.tts_event.is_set()


# ─── cancel_speak 失败不拖垮停止/复位事务（issue #1151） ───


@pytest.mark.asyncio
async def test_cancel_speak_does_not_raise_on_read_timeout(client):
    """语音服务事件循环冻结（TCP 仍 accept 但无响应）时 cancel 超时不抛异常，
    且置位 tts_event 让在途播报等待立即放行——否则停止事务卡在
    wait_for_tts_done 30s、状态迟迟不回 IDLE。"""
    client.tts_event.clear()
    with patch(
        "embodied_agent.speech.client.client.httpx.AsyncClient.post",
        side_effect=httpx.ReadTimeout("frozen"),
    ):
        await client.cancel_speak()
    assert client.tts_event.is_set()


@pytest.mark.asyncio
async def test_cancel_speak_does_not_raise_when_service_down(client):
    """语音服务未连接时 cancel 不抛异常（与 speak 同口径），同样置位事件。"""
    client.tts_event.clear()
    with patch(
        "embodied_agent.speech.client.client.httpx.AsyncClient.post",
        side_effect=httpx.ConnectError("connect error"),
    ):
        await client.cancel_speak()
    assert client.tts_event.is_set()
