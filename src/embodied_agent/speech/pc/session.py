# SPDX-License-Identifier: Apache-2.0
"""Realtime audio session with VAD-based segmentation.

Adapted from MiniMind-O's RealtimeSession.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np

from embodied_agent.speech.pc.vad import SileroVAD


class RealtimeSession:
    """Stateful session that turns a stream of PCM chunks into speech segments."""

    def __init__(
        self,
        vad_path: str | Path,
        sr: int = 16000,
        threshold: float = 0.5,
        min_speech_ms: int = 128,
        min_silence_ms: int = 800,
    ) -> None:
        self.vad = SileroVAD(vad_path)
        self.sr = sr
        self.threshold = threshold
        self.min_speech = int(sr * min_speech_ms / 1000)
        self.min_silence = int(sr * min_silence_ms / 1000)
        self.reset()

    def reset(self) -> None:
        self.vad.reset()
        self.buffer: list[np.ndarray] = []
        self.ring: list[np.ndarray] = []
        self.speaking = False
        self.generating = False
        self.interrupt = False
        self.speech_samples = 0
        self.silence_samples = 0
        self.tail_silence = 0

    def push_chunk(
        self, chunk: np.ndarray, window_size: int = 1024
    ) -> Literal["listening", "speech_start", "speech_end", "interrupt"]:
        """Feed a PCM chunk into the VAD state machine.

        ``chunk`` is expected to be float32 normalized to [-1, 1].
        Returns the session state after processing the chunk.
        """
        status: Literal["listening", "speech_start", "speech_end", "interrupt"] = "listening"
        for i in range(0, len(chunk), window_size):
            window = chunk[i : i + window_size]
            if len(window) < window_size:
                window = np.pad(window, (0, window_size - len(window)))
            prob = self.vad(window, self.sr)
            if prob > self.threshold:
                self.silence_samples = 0
                self.tail_silence = 0
                self.speech_samples += len(window)
                self.buffer.append(window)
                if self.speech_samples >= self.min_speech and not self.speaking:
                    self.speaking = True
                    self.buffer = self.ring + self.buffer
                    self.ring = []
                    status = "speech_start"
                if self.generating and self.speaking:
                    self.interrupt = True
                    return "interrupt"
            elif self.speaking:
                self.silence_samples += len(window)
                self.tail_silence += 1
                self.buffer.append(window)
                if self.silence_samples >= self.min_silence:
                    if self.tail_silence > 1:
                        del self.buffer[-(self.tail_silence - 1) :]
                    self.speaking = False
                    self.speech_samples = 0
                    self.silence_samples = 0
                    self.tail_silence = 0
                    return "speech_end"
            else:
                if self.speech_samples > 0:
                    self.buffer.clear()
                self.speech_samples = 0
                self.ring = [window]
        if self.speaking and status != "speech_start":
            status = "speech_start"
        return status

    def get_audio(self) -> np.ndarray:
        """Return the buffered speech audio and clear the buffer."""
        audio = np.concatenate(self.buffer) if self.buffer else np.array([], dtype=np.float32)
        self.buffer.clear()
        return audio
