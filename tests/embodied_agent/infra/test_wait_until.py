# SPDX-License-Identifier: Apache-2.0
"""wait_until / wait_until_sync 共享助手单测（issue #363 / #903）：条件达成即返回、超时抛出、interval 生效。"""

from __future__ import annotations

import time

import pytest


@pytest.mark.asyncio
async def test_returns_as_soon_as_predicate_true(wait_until):
    """条件达成即返回：不等满 timeout。"""
    calls = 0

    def predicate():
        nonlocal calls
        calls += 1
        return calls >= 3

    started = time.monotonic()
    await wait_until(predicate, timeout=2.0, interval=0.01)
    assert time.monotonic() - started < 1.0
    assert calls >= 3


@pytest.mark.asyncio
async def test_raises_timeout_when_never_true(wait_until):
    """条件永不满足：到 timeout 上限抛 TimeoutError（兜底语义）。"""
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        await wait_until(lambda: False, timeout=0.1, interval=0.01)
    elapsed = time.monotonic() - started
    assert elapsed >= 0.1
    assert elapsed < 1.0


@pytest.mark.asyncio
async def test_interval_controls_poll_spacing(wait_until):
    """轮询间隔由 interval 控制（留调度抖动余量）。"""
    stamps = []

    def predicate():
        stamps.append(time.monotonic())
        return len(stamps) >= 3

    await wait_until(predicate, timeout=1.0, interval=0.05)
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert all(gap >= 0.04 for gap in gaps)


# ─── wait_until_sync（同步线程版，issue #903）：与 async 版三件套平行 ───


def test_sync_returns_as_soon_as_predicate_true(wait_until_sync):
    """条件达成即返回：不等满 timeout（同步线程版）。"""
    calls = 0

    def predicate():
        nonlocal calls
        calls += 1
        return calls >= 3

    started = time.monotonic()
    wait_until_sync(predicate, timeout=2.0, interval=0.01)
    assert time.monotonic() - started < 1.0
    assert calls >= 3


def test_sync_raises_timeout_when_never_true(wait_until_sync):
    """条件永不满足：到 timeout 上限抛 TimeoutError（同步线程版兜底语义）。"""
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        wait_until_sync(lambda: False, timeout=0.1, interval=0.01)
    elapsed = time.monotonic() - started
    assert elapsed >= 0.1
    assert elapsed < 1.0


def test_sync_interval_controls_poll_spacing(wait_until_sync):
    """轮询间隔由 interval 控制（同步线程版，留调度抖动余量）。"""
    stamps = []

    def predicate():
        stamps.append(time.monotonic())
        return len(stamps) >= 3

    wait_until_sync(predicate, timeout=1.0, interval=0.05)
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert all(gap >= 0.04 for gap in gaps)
