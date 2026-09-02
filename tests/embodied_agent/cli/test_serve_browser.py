# SPDX-License-Identifier: Apache-2.0
"""serve 命令自动打开浏览器相关测试。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from embodied_agent.cli import _open_browser_when_ready
from embodied_agent.config import AppConfig


class TestOpenBrowserWhenReady:
    @pytest.mark.asyncio
    async def test_opens_browser_once_server_ready(self):
        """端口就绪后调用系统默认浏览器打开对应 URL。"""
        probe = AsyncMock(side_effect=[ConnectionRefusedError("not ready"), (MagicMock(), MagicMock())])

        with (
            patch("embodied_agent.cli.asyncio.open_connection", probe),
            patch("embodied_agent.cli.webbrowser.open") as mock_open,
        ):
            await _open_browser_when_ready("127.0.0.1", 9999, max_wait_s=1.0)

        mock_open.assert_called_once_with("http://127.0.0.1:9999")

    @pytest.mark.asyncio
    async def test_gives_up_when_server_never_ready(self):
        """端口持续不可达时静默放弃，不调用浏览器。"""
        with (
            patch("embodied_agent.cli.asyncio.open_connection", AsyncMock(side_effect=ConnectionRefusedError)),
            patch("embodied_agent.cli.webbrowser.open") as mock_open,
        ):
            await _open_browser_when_ready("127.0.0.1", 9999, max_wait_s=0.4)

        mock_open.assert_not_called()

    @pytest.mark.asyncio
    async def test_zero_zero_zero_zero_maps_to_localhost(self):
        """监听 0.0.0.0 时，浏览器访问 127.0.0.1。"""
        probe = AsyncMock(return_value=(MagicMock(), MagicMock()))

        with (
            patch("embodied_agent.cli.asyncio.open_connection", probe) as mock_probe,
            patch("embodied_agent.cli.webbrowser.open") as mock_open,
        ):
            await _open_browser_when_ready("0.0.0.0", 8080, max_wait_s=0.4)

        mock_probe.assert_awaited_once_with("127.0.0.1", 8080)
        mock_open.assert_called_once_with("http://127.0.0.1:8080")


class TestWebOpenConfig:
    def test_defaults_to_true(self):
        config = AppConfig(_env_file=None)
        assert config.web_open is True

    def test_can_be_disabled_via_env(self):
        config = AppConfig(_env_file=None, web_open="false")
        assert config.web_open is False
