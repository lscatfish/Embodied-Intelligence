# SPDX-License-Identifier: Apache-2.0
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
      - "kws": sherpa-onnx KeywordSpotter 中文关键词检测（拼音建模，自定义关键词）
    """
    keyword_model_path = Path(keyword_model_path)
    if engine == "azure":
        from .azure_wakeup import AzureKeywordWakeWord

        return AzureKeywordWakeWord(keyword_model_path)
    if engine == "kws":
        from .kws_wakeup import KwsWakeWord

        return KwsWakeWord(
            model_dir=kwargs.get("kws_model_dir", keyword_model_path.parent),
            keywords_file=kwargs.get("kws_keywords_file", keyword_model_path),
            threshold=kwargs.get("kws_threshold", 0.4),
            num_threads=kwargs.get("kws_num_threads", 2),
            precision=kwargs.get("kws_precision", "fp32"),
        )
    raise ValueError(f"unsupported wake word engine: {engine}")
