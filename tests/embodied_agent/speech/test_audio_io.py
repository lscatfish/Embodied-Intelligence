# SPDX-License-Identifier: Apache-2.0
"""Audio I/O tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
from types import SimpleNamespace

import numpy as np
import pytest

import embodied_agent.speech.audio_io as audio_io
from embodied_agent.speech.audio_io import AudioIO, CaptureAudioIO


class _FakeSounddeviceStream:
    """sounddevice 流假体（只伪造 I/O 边界）：持有生产注册的回调，起停为空操作。"""

    def __init__(self, callback: Callable[..., None]) -> None:
        self.callback = callback

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture
def fake_sd(monkeypatch: pytest.MonkeyPatch) -> list[_FakeSounddeviceStream]:
    """伪造 sounddevice 模块（仅 I/O 边界）：按构造顺序记录流假体，供测试投喂音频。"""
    streams: list[_FakeSounddeviceStream] = []

    def _input_stream(**kwargs: object) -> _FakeSounddeviceStream:
        stream = _FakeSounddeviceStream(kwargs["callback"])
        streams.append(stream)
        return stream

    def _output_stream(**kwargs: object) -> _FakeSounddeviceStream:
        stream = _FakeSounddeviceStream(kwargs["callback"])
        streams.append(stream)
        return stream

    monkeypatch.setattr(
        audio_io,
        "sd",
        SimpleNamespace(InputStream=_input_stream, OutputStream=_output_stream),
    )
    return streams


def _feed(stream: _FakeSounddeviceStream, label: str) -> None:
    """按 sounddevice 回调契约投一块音频（块内样本值 = label 的 ASCII 码）。"""
    stream.callback(np.full((4, 1), ord(label), dtype=np.int16), 4, None, None)


async def _stop_and_reap(cap: CaptureAudioIO, task: asyncio.Task, feed: Callable[[str], None]) -> None:
    """收尾：停采集并投喂哑块唤醒一切仍在 executor 里阻塞的 get，再取消消费任务。

    哑块投喂是给修复前实现的孤儿 get 解阻塞，保证测试进程可干净退出；修复后无孤儿，投喂只是无害余量。
    """
    cap.stop()
    for _ in range(12):
        feed("Z")
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_audio_io_playback_callback() -> None:
    aio = AudioIO(sample_rate=16000, blocksize=400, channels=1, dtype="int16")
    await aio.play(np.arange(200, dtype=np.int16))
    out = np.zeros((400, 1), dtype=np.int16)
    aio.playback_callback(out, 400, None, None)
    assert out[0, 0] == 0
    assert out[199, 0] == 199
    assert out[200, 0] == 0


@pytest.mark.asyncio
async def test_audio_io_clear_playback() -> None:
    aio = AudioIO(sample_rate=16000, blocksize=400, channels=1, dtype="int16")
    await aio.play(np.arange(100, dtype=np.int16))
    assert aio.play_queue_size == 1
    aio.clear_playback()
    assert aio.play_queue_size == 0


def test_capture_audio_io_stores_config() -> None:
    cap = CaptureAudioIO(sample_rate=16000, blocksize=1600, channels=1, dtype="int16")
    assert cap.sample_rate == 16000
    assert cap.blocksize == 1600
    assert cap.channels == 1
    assert cap.dtype == "int16"


@pytest.mark.asyncio
async def test_capture_iter_keeps_all_blocks_after_idle_window(fake_sd, wait_until) -> None:
    """回归 #1055：队列空窗若干轮超时轮询后恢复供块，不得有块被遗留的 get 吞掉。

    时序语义本体测试（时序例外）：空窗 sleep 即刺激本身——制造空队列、触发超时轮询路径；
    被测对象是 capture_iter 的轮询取块语义。
    """
    cap = CaptureAudioIO()
    cap.start()
    stream = fake_sd[0]

    def feed(label: str) -> None:
        _feed(stream, label)

    received: list[str] = []

    async def consume() -> None:
        async for chunk in cap.capture_iter():
            received.append(chr(int(chunk[0])))

    task = asyncio.create_task(consume())
    try:
        await asyncio.sleep(0.6)  # 队列空窗 ≥ 2 个轮询周期（周期 0.2s）
        feed("A")
        feed("B")
        feed("C")
        await wait_until(lambda: len(received) >= 3, timeout=2.0)
        assert received == ["A", "B", "C"]
    finally:
        await _stop_and_reap(cap, task, feed)


@pytest.mark.asyncio
async def test_capture_iter_recovers_after_repeated_idle_polls(fake_sd, wait_until) -> None:
    """回归 #1055：连续多轮空窗超时轮询后采集仍能恢复收块（线程不泄漏、无积压吞块）。

    时序语义本体测试（时序例外）：每轮 sleep 制造一个空窗轮询周期，被测对象是轮询恢复语义。
    """
    cap = CaptureAudioIO()
    cap.start()
    stream = fake_sd[0]

    def feed(label: str) -> None:
        _feed(stream, label)

    received: list[str] = []

    async def consume() -> None:
        async for chunk in cap.capture_iter():
            received.append(chr(int(chunk[0])))

    task = asyncio.create_task(consume())
    try:
        for _ in range(4):
            await asyncio.sleep(0.25)  # 每轮空窗 > 1 个轮询周期
            feed("X")
        await wait_until(lambda: len(received) >= 4, timeout=2.0)
        assert received == ["X", "X", "X", "X"]
    finally:
        await _stop_and_reap(cap, task, feed)


@pytest.mark.asyncio
async def test_capture_iter_exits_promptly_after_stop(fake_sd) -> None:
    """停止契约：stop() 后 capture_iter 在一个轮询周期余量内退出。"""
    cap = CaptureAudioIO()
    cap.start()

    async def consume() -> None:
        async for _ in cap.capture_iter():
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.3)  # 空窗，让消费方处于等待取块状态
    cap.stop()
    await asyncio.wait_for(task, timeout=1.0)


@pytest.mark.asyncio
async def test_audio_io_capture_delivers_fed_blocks(fake_sd, wait_until) -> None:
    """收敛后 AudioIO 复用同一采集实现：投喂的块原样到达消费方（接线锁，非重复时序锁）。"""
    aio = AudioIO()
    aio.start()
    stream = fake_sd[0]  # super().start() 先建输入流，再建输出流

    def feed(label: str) -> None:
        _feed(stream, label)

    received: list[str] = []

    async def consume() -> None:
        async for chunk in aio.capture_iter():
            received.append(chr(int(chunk[0])))

    task = asyncio.create_task(consume())
    try:
        feed("Q")
        await wait_until(lambda: len(received) >= 1, timeout=2.0)
        assert received == ["Q"]
    finally:
        await _stop_and_reap(aio, task, feed)
