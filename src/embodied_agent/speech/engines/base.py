"""Base wake word engine interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import numpy as np


class WakeWordEngine(ABC):
    """Common interface for wake word detection engines."""

    sample_rate: int = 16000
    frame_length: int = 1600

    @abstractmethod
    def process(self, pcm: np.ndarray) -> int:
        """Process one audio chunk and return the keyword index, or -1."""

    @abstractmethod
    def reset(self) -> None:
        """Reset the engine for a new detection cycle."""


def create_wake_word_engine(
    engine: str,
    keyword_model_path: str | Path,
    **kwargs: Any,
) -> WakeWordEngine:
    """Factory for wake word engines.

    Supported engines:
      - "azure": Azure Speech keyword recognition (.table model)
      - "porcupine": Picovoice Porcupine (.ppn model)
      - "oww": openWakeWord embedding + sklearn 分类器
    """
    keyword_model_path = Path(keyword_model_path)
    if engine == "azure":
        from .azure_wakeup import AzureKeywordWakeWord

        return AzureKeywordWakeWord(keyword_model_path)
    if engine == "porcupine":
        from .porcupine_wakeup import PorcupineWakeWord

        return PorcupineWakeWord(keyword_path=keyword_model_path, **kwargs)
    if engine == "oww":
        from .oww_wakeup import OwwWakeWord

        return OwwWakeWord(
            model_dir=kwargs.get("oww_model_dir", keyword_model_path.parent),
            classifier_path=kwargs.get("oww_classifier_path", keyword_model_path),
            threshold=kwargs.get("oww_threshold", 0.6),
        )
    raise ValueError(f"unsupported wake word engine: {engine}")
