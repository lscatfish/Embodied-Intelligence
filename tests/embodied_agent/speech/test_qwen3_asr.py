"""Qwen3-ASR tests."""

from __future__ import annotations

import os

import numpy as np
import pytest

from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR


@pytest.mark.skipif(
    not (os.getenv("AUBO_SPEECH_ASR_MODEL_DIR") and os.path.exists(os.getenv("AUBO_SPEECH_ASR_MODEL_DIR"))),
    reason="ASR model not available",
)
def test_qwen3_asr_decode() -> None:
    asr = Qwen3ASR(os.environ["AUBO_SPEECH_ASR_MODEL_DIR"])
    waveform = np.zeros(8000, dtype=np.float32)
    text = asr.decode(waveform)
    assert isinstance(text, str)
