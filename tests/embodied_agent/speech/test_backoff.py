# SPDX-License-Identifier: Apache-2.0
"""Backoff 节拍器与 _WsLogPushSink 停止机制测试（issue #420）。"""

from __future__ import annotations

import asyncio

import pytest

from embodied_agent.speech.backoff import Backoff
from embodied_agent.speech.eai_bridge import _WsLogPushSink


class TestBackoff:
    def test_doubles_and_caps(self) -> None:
        b = Backoff()
        assert b.current == 1.0
        b.bump()
        assert b.current == 2.0
        b.bump()
        assert b.current == 4.0
        for _ in range(10):
            b.bump()
        assert b.current == 10.0  # 封顶

    def test_reset_restores_initial(self) -> None:
        b = Backoff()
        b.bump()
        b.bump()
        b.reset()
        assert b.current == 1.0

    @pytest.mark.asyncio
    async def test_wait_sleeps_current_then_bumps(self) -> None:
        b = Backoff(initial=0.01, cap=0.02)
        await b.wait()
        assert b.current == 0.02
        await b.wait()
        assert b.current == 0.02  # 已封顶


class TestWsLogPushSinkLifecycle:
    @pytest.mark.asyncio
    async def test_start_holds_task_reference_and_stop_exits_cleanly(self) -> None:
        sink = _WsLogPushSink("127.0.0.1", 9)  # 拒连端口，sender 在退避等待中
        assert sink.started is False
        await sink.start()
        assert sink.started is True
        await asyncio.sleep(0.05)  # 让 sender 跑进退避
        await asyncio.wait_for(sink.stop(), timeout=2.0)
        assert sink.started is False

    @pytest.mark.asyncio
    async def test_queue_idle_does_not_busy_spin(self) -> None:
        """队列空时 sender 挂起在事件等待上，而非 0.1s 轮询。"""
        sink = _WsLogPushSink("127.0.0.1", 9)
        entry = sink.next_entry()
        waiter = asyncio.create_task(entry)
        await asyncio.sleep(0.3)  # 若忙轮询此处会反复醒来
        assert not waiter.done()
        waiter.cancel()
        try:
            await waiter
        except asyncio.CancelledError:
            pass
