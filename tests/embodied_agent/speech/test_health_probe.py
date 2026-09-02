# SPDX-License-Identifier: Apache-2.0
"""HTTP 语音服务 /health 就绪探针单测（issue #410）：判定逻辑唯一实现的行为锁。

只伪造 httpx I/O（client.get / new_async_client），措辞与解析逻辑走生产实现。
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from embodied_agent.speech.client.health_probe import (
    WORDING_BOX_SERVICE,
    WORDING_HEALTH_MONITOR,
    WORDING_LOCAL_SERVICE,
    make_speech_probe,
    probe_speech_health,
    probe_speech_health_sync,
)


def _response(status_code: int = 200, payload: dict | None = None) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.json.return_value = payload if payload is not None else {"ready": True, "checks": {"asr": True}}
    return resp


def _client(get_side_effect=None, get_return_value=None) -> MagicMock:
    client = MagicMock(spec=httpx.Client)
    if get_side_effect is not None:
        client.get.side_effect = get_side_effect
    else:
        client.get.return_value = get_return_value
    return client


class TestSyncProbe:
    def test_ready_200(self):
        client = _client(get_return_value=_response(200, {"ready": True, "checks": {"asr": True}}))

        result = probe_speech_health_sync("http://x:8765", timeout=2.0, wording=WORDING_LOCAL_SERVICE, client=client)

        assert result.ready is True
        assert result.reachable is True
        assert result.msg == "已就绪"
        assert result.status_code == 200
        client.get.assert_called_once_with("http://x:8765/health", timeout=2.0)

    def test_not_ready_lists_missing_for_monitor_wording(self):
        """健康监控措辞：未就绪时列出 checks 中未通过项（前端 PrecheckPanel 直接展示）。"""
        payload = {"ready": False, "checks": {"asr": False, "tts": True, "wakeup": False}}
        client = _client(get_return_value=_response(200, payload))

        result = probe_speech_health_sync("http://x:8765", client=client, wording=WORDING_HEALTH_MONITOR)

        assert result.ready is False
        assert result.msg == "未就绪: asr, wakeup"
        assert result.missing == ("asr", "wakeup")

    def test_not_ready_plain_wording_ignores_checks(self):
        payload = {"ready": False, "checks": {"asr": False}}
        client = _client(get_return_value=_response(200, payload))

        result = probe_speech_health_sync("http://x:8765", client=client, wording=WORDING_LOCAL_SERVICE)

        assert result.msg == "服务未就绪（模型检查失败）"

    def test_not_ready_without_missing_falls_back_to_plain(self):
        client = _client(get_return_value=_response(200, {"ready": False}))

        result = probe_speech_health_sync("http://x:8765", client=client, wording=WORDING_HEALTH_MONITOR)

        assert result.msg == "未就绪"

    def test_non_200_reports_status(self):
        client = _client(get_return_value=_response(503, {}))

        result = probe_speech_health_sync("http://x:8765", client=client, wording=WORDING_LOCAL_SERVICE)

        assert result.reachable is True
        assert result.ready is False
        assert result.msg == "HTTP 503"
        assert result.status_code == 503

    def test_connect_error_is_unreachable(self):
        client = _client(get_side_effect=httpx.ConnectError("refused"))

        monitor = probe_speech_health_sync("http://x:8765", client=client, wording=WORDING_HEALTH_MONITOR)
        local = probe_speech_health_sync(
            "http://x:8765", client=_client(get_side_effect=httpx.ConnectError("x")), wording=WORDING_LOCAL_SERVICE
        )

        assert monitor.reachable is False
        assert monitor.msg == "未连接"
        assert local.msg == "端口占用但 /health 不可达"

    def test_other_exception_is_check_error(self):
        client = _client(get_side_effect=httpx.ReadTimeout("slow"))

        result = probe_speech_health_sync("http://x:8765", client=client, wording=WORDING_HEALTH_MONITOR)

        assert result.reachable is False
        assert result.msg.startswith("检查异常: ")
        assert result.error is not None

    def test_retries_until_ready(self):
        client = _client(
            get_side_effect=[
                httpx.ConnectError("booting"),
                _response(200, {"ready": False, "checks": {}}),
                _response(200, {"ready": True, "checks": {"asr": True}}),
            ]
        )

        result = probe_speech_health_sync("http://x:8765", client=client, retries=5, wording=WORDING_LOCAL_SERVICE)

        assert result.ready is True
        assert client.get.call_count == 3

    def test_retries_exhausted_returns_last_result(self):
        client = _client(get_side_effect=httpx.ConnectError("down"))

        result = probe_speech_health_sync("http://x:8765", client=client, retries=3, wording=WORDING_LOCAL_SERVICE)

        assert result.ready is False
        assert client.get.call_count == 3


class TestAsyncProbe:
    @staticmethod
    def _async_client_cm(resp_or_exc):
        """伪造 new_async_client 的异步上下文管理器：get 返回预设响应或抛预设异常。"""

        class _Client:
            async def get(self, *args, **kwargs):
                if isinstance(resp_or_exc, Exception):
                    raise resp_or_exc
                return resp_or_exc

        class _CM:
            async def __aenter__(self):
                return _Client()

            async def __aexit__(self, *args):
                return None

        return _CM()

    @pytest.mark.asyncio
    async def test_async_ready(self):
        cm = self._async_client_cm(_response(200, {"ready": True, "checks": {"asr": True}}))
        with patch("embodied_agent.speech.client.health_probe.new_async_client", return_value=cm):
            result = await probe_speech_health("http://box:8765", wording=WORDING_BOX_SERVICE)

        assert result.ready is True
        assert result.msg == "已就绪"

    @pytest.mark.asyncio
    async def test_async_exception_uses_box_wording(self):
        """盒子切换探测措辞：所有异常统一为「盒子语音服务不可达」。"""
        cm = self._async_client_cm(httpx.ConnectError("no route"))
        with patch("embodied_agent.speech.client.health_probe.new_async_client", return_value=cm):
            result = await probe_speech_health("http://box:8765", wording=WORDING_BOX_SERVICE)

        assert result.reachable is False
        assert result.msg.startswith("盒子语音服务不可达: ")
        assert WORDING_BOX_SERVICE.unreachable == WORDING_BOX_SERVICE.check_error


class TestMakeSpeechProbe:
    """make_speech_probe 适配器（issue #814）：WS 捷径 + HTTP 兜底 + client 生命周期锁。"""

    @pytest.mark.asyncio
    async def test_ws_shortcut_skips_http(self):
        """WS 已连接捷径命中：不发 HTTP（捷径是优化不是分叉，#410 注释口径保留）。"""
        connected = MagicMock(return_value=True)
        client = _client()
        probe = make_speech_probe(connected, url="http://x:8765", client=client)

        result = await probe()

        assert result == (True, "已连接")
        client.get.assert_not_called()
        connected.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_ws_disconnected_falls_back_to_sync_probe(self):
        """WS 未连接走 probe_speech_health_sync 兜底：就绪判定结果原样返回。"""
        connected = MagicMock(return_value=False)
        client = _client(get_return_value=_response(200, {"ready": True, "checks": {"asr": True}}))
        probe = make_speech_probe(connected, url="http://x:8765", client=client)

        result = await probe()

        assert result == (True, "已就绪")
        client.get.assert_called_once_with("http://x:8765/health", timeout=2.0)

    @pytest.mark.asyncio
    async def test_lazily_creates_client_when_not_injected(self):
        """未注入 client 时经 new_client() 惰性创建（共享 SSLContext，issue #355）。"""
        connected = MagicMock(return_value=False)
        client = _client(get_return_value=_response(200, {"ready": True, "checks": {}}))
        with patch("embodied_agent.speech.client.health_probe.new_client", return_value=client):
            probe = make_speech_probe(connected, url="http://x:8765")
            result = await probe()

        assert result == (True, "已就绪")
        client.get.assert_called_once()
        await probe.close()
        client.close.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_close_releases_client_idempotently(self):
        """close() 释放 httpx client 且幂等：二次 close 不重复关闭。"""
        connected = MagicMock(return_value=False)
        client = _client(get_return_value=_response(200, {"ready": True, "checks": {}}))
        probe = make_speech_probe(connected, url="http://x:8765", client=client)
        await probe()
        assert client.get.called

        await probe.close()

        client.close.assert_called_once_with()
        await probe.close()
        client.close.assert_called_once_with()
