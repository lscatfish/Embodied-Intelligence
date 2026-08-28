# SPDX-License-Identifier: Apache-2.0
"""sounddevice-based audio capture and playback."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from queue import Empty, Queue

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - optional dependency
    sd = None


class AudioIO:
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
        if sd is None:
            raise RuntimeError("sounddevice is required for AudioIO")
        self.sample_rate = sample_rate
        self.blocksize = blocksize
        self.channels = channels
        self.dtype = dtype
        self.input_device = input_device
        self.output_device = output_device
        self._capture_queue: Queue[np.ndarray] = Queue(maxsize=10)
        self._play_queue: Queue[np.ndarray] = Queue()
        self._stop_event = asyncio.Event()
        self._input_stream: sd.InputStream | None = None
        self._output_stream: sd.OutputStream | None = None

    def _capture_callback(self, indata, frames, time_info, status) -> None:
        try:
            self._capture_queue.put_nowait(indata.copy().squeeze())
        except Exception:
            pass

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

    async def capture_iter(self) -> AsyncIterator[np.ndarray]:
        loop = asyncio.get_event_loop()
        while not self._stop_event.is_set():
            try:
                chunk = await asyncio.wait_for(
                    loop.run_in_executor(None, self._capture_queue.get),
                    timeout=0.2,
                )
                yield chunk
            except asyncio.TimeoutError:
                continue

    async def play(self, pcm: np.ndarray) -> None:
        self._play_queue.put(pcm)

    def start(self) -> None:
        self._input_stream = sd.InputStream(
            samplerate=self.sample_rate,
            blocksize=self.blocksize,
            channels=self.channels,
            dtype=self.dtype,
            device=self.input_device,
            callback=self._capture_callback,
        )
        self._output_stream = sd.OutputStream(
            samplerate=self.sample_rate,
            blocksize=self.blocksize,
            channels=self.channels,
            dtype=self.dtype,
            device=self.output_device,
            callback=self.playback_callback,
        )
        self._input_stream.start()
        self._output_stream.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._input_stream:
            self._input_stream.stop()
            self._input_stream.close()
            self._input_stream = None
        if self._output_stream:
            self._output_stream.stop()
            self._output_stream.close()
            self._output_stream = None

    def clear_playback(self) -> None:
        while not self._play_queue.empty():
            try:
                self._play_queue.get_nowait()
            except Empty:
                break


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
        loop = asyncio.get_event_loop()
        while not self._stop_event.is_set():
            try:
                chunk = await asyncio.wait_for(
                    loop.run_in_executor(None, self._capture_queue.get),
                    timeout=0.2,
                )
                yield chunk
            except asyncio.TimeoutError:
                continue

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
