"""Piper TTS engine."""

from __future__ import annotations

import io
import wave
from pathlib import Path
from typing import Any

import numpy as np

try:
    from piper import PiperVoice
except Exception:  # pragma: no cover - optional dependency
    PiperVoice = None


class PiperTTS:
    """Offline TTS using Piper."""

    def __init__(
        self,
        model_path: str | Path,
        config_path: str | Path | None = None,
        length_scale: float = 1.05,
        noise_scale: float = 0.6,
        noise_w: float = 0.75,
    ) -> None:
        if PiperVoice is None:
            raise RuntimeError("piper-tts is required for PiperTTS")
        model_path = Path(model_path)
        if config_path is None:
            config_path = model_path.with_suffix(".onnx.json")
        self.voice = PiperVoice.load(str(model_path), str(config_path))
        self.speaker_id = self.voice.config.speaker_id_map.get("default", 0)
        self.synth_args: dict[str, Any] = {
            "length_scale": length_scale,
            "noise_scale": noise_scale,
            "noise_w": noise_w,
        }

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        """Synthesize text and return (int16 PCM, sample_rate)."""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav_file:
            self.voice.synthesize(
                text,
                wav_file,
                speaker_id=self.speaker_id,
                **self.synth_args,
            )
        buf.seek(0)
        with wave.open(buf, "rb") as wf:
            nchannels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            nframes = wf.getnframes()
            raw = wf.readframes(nframes)
        pcm = np.frombuffer(raw, dtype=np.int16)
        if nchannels == 2:
            pcm = pcm.reshape(-1, 2)[:, 0]
        if sampwidth != 2:
            pcm = (pcm / (2 ** (8 * sampwidth - 1))).astype(np.float32)
            pcm = (pcm * 32767).astype(np.int16)
        return pcm, framerate
