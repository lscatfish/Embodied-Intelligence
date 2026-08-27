# SPDX-License-Identifier: Apache-2.0
"""Piper TTS engine."""

from __future__ import annotations

from pathlib import Path

import numpy as np

try:
    from piper import PiperVoice
    from piper.config import SynthesisConfig
except Exception:  # pragma: no cover - optional dependency
    PiperVoice = None
    SynthesisConfig = None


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
        self._syn_config = SynthesisConfig(
            speaker_id=self.speaker_id,
            length_scale=length_scale,
            noise_scale=noise_scale,
            noise_w_scale=noise_w,
        )

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        """Synthesize text and return (int16 PCM, sample_rate)."""
        chunks: list[bytes] = []
        for chunk in self.voice.synthesize(text, syn_config=self._syn_config):
            chunks.append(chunk.audio_int16_bytes)
        pcm = np.frombuffer(b"".join(chunks), dtype=np.int16)
        return pcm, self.voice.config.sample_rate
