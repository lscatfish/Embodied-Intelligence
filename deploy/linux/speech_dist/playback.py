# SPDX-License-Identifier: Apache-2.0
"""本地播放（LocalPlayback）：盒子端推理的音频输出。

与 src 侧 BridgeConnection 对外接口对齐（next_playback_seq / send_playback /
wait_playback_done / mark_all_done / cancel_playback / close），内部用 ALSA aplay
播放 WAV，不经过 WS。播放进程退出后按 seq 记账，唤醒等待方。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import wave
from pathlib import Path
from threading import Timer

import numpy as np
from loguru import logger


class AplayPlayer:
    """把 PCM 写 WAV 并用 aplay 播放；cancel 可打断当前播放。"""

    def __init__(self) -> None:
        self._buffer: bytearray | None = None
        self._sample_rate: int = 16000
        self._channels: int = 1
        self._sample_width: int = 2
        self._process: subprocess.Popen | None = None

    def start(self, sample_rate: int = 16000, channels: int = 1, sample_width: int = 2) -> None:
        self.cancel()
        self._sample_rate = sample_rate
        self._channels = channels
        self._sample_width = sample_width
        self._buffer = bytearray()

    def feed(self, pcm_bytes: bytes) -> None:
        if self._buffer is not None:
            self._buffer.extend(pcm_bytes)

    def _write_wav(self, path: Path) -> None:
        if self._buffer is None:
            return
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(self._channels)
            wf.setsampwidth(self._sample_width)
            wf.setframerate(self._sample_rate)
            wf.writeframes(self._buffer)

    def finish(self) -> subprocess.Popen | None:
        """结束一段音频，写 WAV 并启动 aplay 播放。返回播放进程（无内容时 None）。"""
        if self._buffer is None or len(self._buffer) == 0:
            self._buffer = None
            return None
        fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="box_speech_tts_")
        try:
            os.close(fd)
        except Exception:
            pass
        wav_path = Path(tmp_path)
        try:
            self._write_wav(wav_path)
            logger.info(f"Playing WAV via aplay: {wav_path} ({len(self._buffer)} bytes)")
            self._process = subprocess.Popen(
                ["aplay", "-D", "default", str(wav_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            Timer(0.5, self._cleanup_wav, args=[wav_path, self._process]).start()
            return self._process
        except Exception:
            logger.exception("aplay playback failed")
            wav_path.unlink(missing_ok=True)
            return None
        finally:
            self._buffer = None

    def _cleanup_wav(self, wav_path: Path, proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                Timer(0.5, self._cleanup_wav, args=[wav_path, proc]).start()
                return
            wav_path.unlink(missing_ok=True)
        except Exception:
            pass

    def cancel(self) -> None:
        self._buffer = None
        if self._process is not None and self._process.poll() is None:
            proc = self._process
            try:
                proc.terminate()
                Timer(0.5, self._force_kill, args=[proc]).start()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            finally:
                self._process = None

    @staticmethod
    def _force_kill(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass


class LocalPlayback:
    """本地播放回执跟踪：播放完成按 seq 记账，唤醒 wait_playback_done。"""

    def __init__(self) -> None:
        self._player = AplayPlayer()
        self._playback_seq = 0
        self._playback_done_seq = 0
        self._playback_done_event = asyncio.Event()
        self._active: set[asyncio.Task] = set()
        self._active_procs: list[subprocess.Popen] = []

    @property
    def ws(self):
        """兼容旧属性名：本地播放无 WS，恒为 None。"""
        return None

    def next_playback_seq(self) -> int:
        self._playback_seq += 1
        return self._playback_seq

    def on_playback_done(self, seq: int | None) -> None:
        if seq is None:
            return
        if seq > self._playback_done_seq:
            self._playback_done_seq = seq
            self._playback_done_event.set()

    async def wait_playback_done(self, seq: int, timeout: float) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        while self._playback_done_seq < seq:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False
            self._playback_done_event.clear()
            try:
                await asyncio.wait_for(self._playback_done_event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return False
        return True

    async def send_playback(self, pcm: np.ndarray, sr: int, seq: int) -> None:
        """本地播放一段 PCM：写 WAV → aplay，后台监视进程退出后按 seq 记账。"""
        data = pcm.tobytes()
        player = self._player
        player.start(sample_rate=sr)
        player.feed(data)
        proc = player.finish()
        if proc is None:
            self.on_playback_done(seq)
            return
        self._active_procs.append(proc)
        task = asyncio.create_task(self._watch_proc(proc, seq))
        self._active.add(task)
        task.add_done_callback(self._active.discard)

    async def _watch_proc(self, proc: subprocess.Popen, seq: int) -> None:
        try:
            while proc.poll() is None:
                await asyncio.sleep(0.1)
        finally:
            try:
                self._active_procs.remove(proc)
            except ValueError:
                pass
        logger.info(f"Playback done (seq={seq})")
        self.on_playback_done(seq)

    async def cancel_playback(self) -> None:
        self._player.cancel()
        for proc in list(self._active_procs):
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
        self.mark_all_done()

    def mark_all_done(self) -> None:
        self._playback_done_seq = self._playback_seq
        self._playback_done_event.set()

    async def close(self) -> None:
        await self.cancel_playback()
