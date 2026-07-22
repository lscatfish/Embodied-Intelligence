"""Porcupine wake word engine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from embodied_agent.speech.engines.base import WakeWordEngine

try:
    import pvporcupine
except Exception:  # pragma: no cover - optional dependency
    pvporcupine = None


class PorcupineWakeWord(WakeWordEngine):
    """Wrapper around Picovoice Porcupine for wake word detection."""

    def __init__(
        self,
        keyword_path: str | Path,
        access_key: str | None = None,
        model_path: str | Path | None = None,
        sensitivity: float = 0.5,
    ) -> None:
        if pvporcupine is None:
            raise RuntimeError("pvporcupine is required for PorcupineWakeWord")
        kwargs: dict[str, Any] = {
            "keyword_paths": [str(keyword_path)],
            "sensitivities": [float(sensitivity)],
        }
        if access_key:
            kwargs["access_key"] = access_key
        if model_path:
            kwargs["model_path"] = str(model_path)
        self._porcupine = pvporcupine.create(**kwargs)

    @property
    def sample_rate(self) -> int:
        return self._porcupine.sample_rate

    @property
    def frame_length(self) -> int:
        return self._porcupine.frame_length

    def process(self, pcm: np.ndarray) -> int:
        """Process one Porcupine frame.

        Returns -1 if no keyword was detected, otherwise the keyword index.
        """
        if pcm.dtype != np.int16:
            pcm = pcm.astype(np.int16)
        if len(pcm) < self.frame_length:
            pcm = np.pad(pcm, (0, self.frame_length - len(pcm)))
        elif len(pcm) > self.frame_length:
            pcm = pcm[: self.frame_length]
        return self._porcupine.process(pcm.tobytes())

    def reset(self) -> None:
        """Porcupine does not expose reset; new detection cycles start automatically."""

    def __del__(self) -> None:
        if hasattr(self, "_porcupine") and self._porcupine:
            self._porcupine.delete()
