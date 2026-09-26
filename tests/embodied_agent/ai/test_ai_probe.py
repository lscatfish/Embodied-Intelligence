# SPDX-License-Identifier: Apache-2.0
"""AIClient.probe 轻量探活测试：连通 / 不可达两态（mock httpx，无需真实模型服务）。

probe 经 asyncio.to_thread 用同步 httpx.Client 探活（避免异步 httpx 阻塞事件循环），
故 mock 同步 Client（同步 with + 同步 get）。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from embodied_agent.ai.client import AIClient


def _make_client(base_url: str = "http://localhost:1234/v1") -> AIClient:
    with patch("embodied_agent.ai.client.AsyncOpenAI"):
        return AIClient(base_url=base_url, model="test-model")


def _mock_http(*, get_side_effect=None, status_code: int = 200) -> MagicMock:
    """构造支持同步 with 的 httpx.Client mock。"""
    http = MagicMock()
    resp = MagicMock(status_code=status_code)
    http.get = MagicMock(return_value=resp, side_effect=get_side_effect)
    http.__enter__ = MagicMock(return_value=http)
    http.__exit__ = MagicMock(return_value=False)
    return http


class TestAIProbe:
    @pytest.mark.asyncio
    async def test_probe_reachable(self):
        client = _make_client()
        http = _mock_http(status_code=200)
        with patch("httpx.Client", return_value=http):
            assert await client.probe() is True
        # 带鉴权头：云端服务（deepseek）无头 /models 401 → 状态条假离线
        http.get.assert_called_once_with(
            "http://localhost:1234/v1/models",
            timeout=2.0,
            headers={"Authorization": "Bearer not-needed"},
        )

    @pytest.mark.asyncio
    async def test_probe_unreachable(self):
        import httpx

        client = _make_client()
        http = _mock_http(get_side_effect=httpx.ConnectError("connection refused"))
        with patch("httpx.Client", return_value=http):
            assert await client.probe() is False

    @pytest.mark.asyncio
    async def test_probe_non_200_is_offline(self):
        client = _make_client()
        http = _mock_http(status_code=500)
        with patch("httpx.Client", return_value=http):
            assert await client.probe() is False

    @pytest.mark.asyncio
    async def test_close_releases_inference_and_probe_clients(self):
        inference_client = MagicMock()
        inference_client.close = AsyncMock()
        client = AIClient(base_url="http://localhost:1234/v1", model="test-model", inference_client=inference_client)
        http = _mock_http(status_code=200)
        with patch("httpx.Client", return_value=http):
            await client.probe()  # 内部惰性创建探活 client（httpx.Client）
        assert http.get.called  # 探活已走该 mock client

        await client.close()

        inference_client.close.assert_awaited_once_with()
        http.close.assert_called_once_with()
        # close 后再次探活应重建新 client（close 已把旧探活 client 置空）：
        # 若未置空会复用已关闭的旧 client，新 mock 的 get 不会被调用 → 断言失败
        http2 = _mock_http(status_code=200)
        with patch("httpx.Client", return_value=http2):
            assert await client.probe() is True
        http2.get.assert_called_once_with(
            "http://localhost:1234/v1/models",
            timeout=2.0,
            headers={"Authorization": "Bearer not-needed"},
        )

    @pytest.mark.asyncio
    async def test_probe_does_not_block_event_loop(self):
        """探活打到不可达端口也不阻塞事件循环（首页状态条假离线根因回归）。

        旧实现用异步 httpx，打到拒连端口会阻塞事件循环约 2~3s（Windows 实测），
        与机器人/视觉 TCP 探活并发 gather 时饿死其 readline → 假离线。改 to_thread
        后只阻塞工作线程，事件循环心跳空档应远小于探活超时。用真实 httpx（不 mock）。
        """
        import asyncio
        import time

        client = _make_client(base_url="http://127.0.0.1:1/v1")  # 必然拒连的端口

        gaps: list[float] = []
        stop = asyncio.Event()

        async def heartbeat():
            last = time.monotonic()
            while not stop.is_set():
                await asyncio.sleep(0.02)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        hb = asyncio.create_task(heartbeat())
        await asyncio.sleep(0.1)
        result = await client.probe()  # 不可达 → False，但不得阻塞事件循环
        await asyncio.sleep(0.1)
        stop.set()
        hb.cancel()

        assert result is False
        assert max(gaps) < 0.5  # 旧异步 httpx 会出现 ≥2s 空档
