"""Piper TTS tests."""

from __future__ import annotations

import os

import numpy as np
import pytest

from embodied_agent.speech.engines.piper_tts import PiperTTS


@pytest.mark.skipif(
    not os.getenv("AUBO_SPEECH_TTS_MODEL_PATH") or not os.path.exists(os.getenv("AUBO_SPEECH_TTS_MODEL_PATH")),
    reason="TTS model not available",
)
def test_piper_tts_synthesize() -> None:
    tts = PiperTTS(os.environ["AUBO_SPEECH_TTS_MODEL_PATH"])
    pcm, sr = tts.synthesize("你好")
    assert sr > 0
    assert pcm.dtype == np.int16
    assert len(pcm) > 0
