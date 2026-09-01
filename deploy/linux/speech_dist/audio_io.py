# SPDX-License-Identifier: Apache-2.0
"""sounddevice-based audio capture and playback."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from functools import partial
from queue import Empty, Queue

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - optional dependency
    sd = None

# 采集队列单轮等待上限：既是在 executor 里阻塞的 Queue.get 最长占用线程的时间，
# 也是 stop 响应性的上界（每轮空手而归后回到循环头检查停止标志）。
_CAPTURE_POLL_S = 0.2


class CaptureAudioIO:
    """Capture-only sounddevice wrapper for the EAI_BOX bridge."""

    def __init__(
        self,
        sample_rate: int = 16000,
        blocksize: int = 1600,
        channels: int = 1,
        dtype: str = "int16",
        input_device: int | str | None = None,
    ) -> None:
        if sd is None:
            raise RuntimeError("sounddevice is required for CaptureAudioIO")
        self.sample_rate = sample_rate
        self.blocksize = blocksize
        self.channels = channels
        self.dtype = dtype
        self.input_device = input_device
        self._capture_queue: Queue[np.ndarray] = Queue(maxsize=10)
        self._stop_event = asyncio.Event()
        self._input_stream: sd.InputStream | None = None

    def _capture_callback(self, indata, frames, time_info, status) -> None:
        try:
            self._capture_queue.put_nowait(indata.copy().squeeze())
        except Exception:
            pass

    async def capture_iter(self) -> AsyncIterator[np.ndarray]:
        """逐块产出采集音频。

        阻塞等待放在 executor 里且由 Queue.get(timeout=...) 自限时：asyncio 取消
        传不到 RUNNING 中的 executor future，若用无限期 get 配 wait_for 轮询，每次
        超时都会遗留一个孤儿线程并在数据恢复时吞块丢弃（issue #1055）。自限时 get
        超时抛 Empty 即归还线程，空窗零泄漏、恢复零吞块。
        """
        loop = asyncio.get_event_loop()
        while not self._stop_event.is_set():
            try:
                chunk = await loop.run_in_executor(None, partial(self._capture_queue.get, timeout=_CAPTURE_POLL_S))
            except Empty:
                continue
            yield chunk

    def start(self) -> None:
        self._input_stream = sd.InputStream(
            samplerate=self.sample_rate,
            blocksize=self.blocksize,
            channels=self.channels,
            dtype=self.dtype,
            device=self.input_device,
            callback=self._capture_callback,
        )
        self._input_stream.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._input_stream:
            self._input_stream.stop()
            self._input_stream.close()
            self._input_stream = None


class AudioIO(CaptureAudioIO):
    """Async-friendly wrapper around sounddevice input/output streams."""

    def __init__(
        self,
        sample_rate: int = 16000,
        blocksize: int = 1600,
        channels: int = 1,
        dtype: str = "int16",
        input_device: int | str | None = None,
        output_device: int | str | None = None,
    ) -> None:
        super().__init__(
            sample_rate=sample_rate,
            blocksize=blocksize,
            channels=channels,
            dtype=dtype,
            input_device=input_device,
        )
        self.output_device = output_device
        self._play_queue: Queue[np.ndarray] = Queue()
        self._output_stream: sd.OutputStream | None = None

    def playback_callback(self, outdata, frames, time_info, status) -> None:
        try:
            chunk = self._play_queue.get_nowait()
            if len(chunk) >= frames:
                outdata[:] = chunk[:frames].reshape(-1, 1) if self.channels == 1 else chunk[:frames]
                if len(chunk) > frames:
                    self._play_queue.put(chunk[frames:])
            else:
                outdata[: len(chunk)] = chunk.reshape(-1, 1) if self.channels == 1 else chunk
                outdata[len(chunk) :] = 0
        except Empty:
            outdata[:] = 0

    @property
    def play_queue_size(self) -> int:
        """播放队列当前积压块数（只读观测）。"""
        return self._play_queue.qsize()

    async def play(self, pcm: np.ndarray) -> None:
        self._play_queue.put(pcm)

    def clear_playback(self) -> None:
        while not self._play_queue.empty():
            try:
                self._play_queue.get_nowait()
            except Empty:
                break

    def start(self) -> None:
        super().start()
        self._output_stream = sd.OutputStream(
            samplerate=self.sample_rate,
            blocksize=self.blocksize,
            channels=self.channels,
            dtype=self.dtype,
            device=self.output_device,
            callback=self.playback_callback,
        )
        self._output_stream.start()

    def stop(self) -> None:
        super().stop()
        if self._output_stream:
            self._output_stream.stop()
            self._output_stream.close()
            self._output_stream = None
