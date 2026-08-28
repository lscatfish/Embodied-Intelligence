# SPDX-License-Identifier: Apache-2.0
"""Web 运行时退出顺序回归测试。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from embodied_agent.cli import _serve_with_exit_cleanup


class _GracefulServerWaitingForRequest:
    """模拟 Uvicorn：收到退出信号后仍等待活动请求结束。"""

    def __init__(self) -> None:
        self.should_exit = False
        self.started = asyncio.Event()
        self.request_released = asyncio.Event()

    async def serve(self) -> None:
        self.started.set()
        while not self.should_exit:
            await asyncio.sleep(0)
        await self.request_released.wait()


@pytest.mark.asyncio
async def test_exit_signal_closes_resources_before_server_waits_for_requests():
    """第一次退出信号应先打断设备 I/O，再等待 Uvicorn 完成优雅关闭。"""
    server = _GracefulServerWaitingForRequest()
    cleanup = AsyncMock(side_effect=server.request_released.set)

    serving = asyncio.create_task(_serve_with_exit_cleanup(server, cleanup, poll_interval_s=0.01))
    await asyncio.wait_for(server.started.wait(), timeout=0.2)
    server.should_exit = True

    await asyncio.wait_for(serving, timeout=0.5)
    cleanup.assert_awaited_once_with()
