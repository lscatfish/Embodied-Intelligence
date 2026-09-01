# SPDX-License-Identifier: Apache-2.0
"""Web 运行时退出顺序回归测试。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from embodied_agent.cli import _close_resources, _serve_with_exit_cleanup
from embodied_agent.health import SERVICE_LABELS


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


@pytest.mark.asyncio
async def test_graceful_exit_closes_all_components_without_error():
    """优雅退出各组件收齐全且不抛异常（issue #1020 回归：labels 6 vs results 5 曾必抛 ValueError）。

    关闭全部成功 → 各组件按序关闭、无 shutdown_error 告警、函数不抛；走真实退出链路
    `_serve_with_exit_cleanup`，收尾清单 label/结果由 zip(strict=True) 哨兵对齐。
    """
    server = _GracefulServerWaitingForRequest()
    logger = Mock()
    closed: list[str] = []

    async def _close(name: str) -> None:
        closed.append(name)

    async def cleanup() -> None:
        await _close_resources(
            logger,
            close_health_monitor=lambda: _close("健康监控"),
            close_announcer=lambda: _close("播报"),
            shutdown_items=(
                (SERVICE_LABELS["robot"], lambda: _close("机器人")),
                (SERVICE_LABELS["vision"], lambda: _close("视觉")),
                (SERVICE_LABELS["speech"], lambda: _close("语音")),
                (SERVICE_LABELS["ai"], lambda: _close("大模型")),
            ),
        )
        server.request_released.set()

    serving = asyncio.create_task(_serve_with_exit_cleanup(server, cleanup, poll_interval_s=0.01))
    await asyncio.wait_for(server.started.wait(), timeout=0.2)
    server.should_exit = True
    await asyncio.wait_for(serving, timeout=0.5)

    assert closed == ["健康监控", "播报", "机器人", "视觉", "语音", "大模型"]
    logger.log.assert_not_called()


@pytest.mark.asyncio
async def test_close_resources_device_failure_logs_warning_and_closes_others():
    """单个设备关闭失败 → 记 shutdown_error 告警且不抛出，其余组件照常关闭。"""
    logger = Mock()
    closed: list[str] = []

    async def _close(name: str) -> None:
        closed.append(name)

    async def _boom() -> None:
        raise RuntimeError("设备断线")

    await _close_resources(
        logger,
        close_health_monitor=lambda: _close("健康监控"),
        close_announcer=lambda: _close("播报"),
        shutdown_items=(
            (SERVICE_LABELS["vision"], _boom),
            (SERVICE_LABELS["ai"], lambda: _close("大模型")),
        ),
    )

    assert closed == ["健康监控", "播报", "大模型"]
    logger.log.assert_called_once_with(
        "agent", "shutdown_error", f"关闭{SERVICE_LABELS['vision']}资源失败: 设备断线", level="warning"
    )


@pytest.mark.asyncio
async def test_close_resources_health_monitor_failure_still_closes_devices():
    """健康监控关闭失败 → 记告警且不抛出，设备照常关闭（先停看门狗不阻断收尾）。"""
    logger = Mock()
    closed: list[str] = []

    async def _close(name: str) -> None:
        closed.append(name)

    async def _boom() -> None:
        raise RuntimeError("看门狗残留")

    await _close_resources(
        logger,
        close_health_monitor=_boom,
        close_announcer=lambda: _close("播报"),
        shutdown_items=((SERVICE_LABELS["robot"], lambda: _close("机器人")),),
    )

    assert closed == ["播报", "机器人"]
    logger.log.assert_called_once_with("agent", "shutdown_error", "关闭健康监控资源失败: 看门狗残留", level="warning")
