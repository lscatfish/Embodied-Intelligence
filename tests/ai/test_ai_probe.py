"""AIClient.probe 轻量探活测试：连通 / 不可达两态（mock httpx，无需真实模型服务）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from embodied_agent.ai.client import AIClient


def _make_client() -> AIClient:
    with patch("embodied_agent.ai.client.AsyncOpenAI"):
        return AIClient(base_url="http://localhost:1234/v1", model="test-model")


def _mock_http(*, get_side_effect=None, status_code: int = 200) -> MagicMock:
    """构造支持 async with 的 httpx.AsyncClient mock。"""
    http = MagicMock()
    resp = MagicMock(status_code=status_code)
    http.get = AsyncMock(return_value=resp, side_effect=get_side_effect)
    http.__aenter__ = AsyncMock(return_value=http)
    http.__aexit__ = AsyncMock(return_value=False)
    return http


class TestAIProbe:
    @pytest.mark.asyncio
    async def test_probe_reachable(self):
        client = _make_client()
        http = _mock_http(status_code=200)
        with patch("httpx.AsyncClient", return_value=http):
            assert await client.probe() is True
        http.get.assert_awaited_once_with("http://localhost:1234/v1/models")

    @pytest.mark.asyncio
    async def test_probe_unreachable(self):
        import httpx

        client = _make_client()
        http = _mock_http(get_side_effect=httpx.ConnectError("connection refused"))
        with patch("httpx.AsyncClient", return_value=http):
            assert await client.probe() is False

    @pytest.mark.asyncio
    async def test_probe_non_200_is_offline(self):
        client = _make_client()
        http = _mock_http(status_code=500)
        with patch("httpx.AsyncClient", return_value=http):
            assert await client.probe() is False
