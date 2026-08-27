# SPDX-License-Identifier: Apache-2.0
"""Piper TTS tests."""

from __future__ import annotations

import os

import numpy as np
import pytest

from embodied_agent.speech.engines.piper_tts import PiperTTS


# skipif 登记（#686，环境在线性）：守卫条件 = 环境变量 AUBO_SPEECH_TTS_MODEL_PATH
# 已设置且路径存在；依赖资源 = piper TTS 模型文件（speech_models/tts，gitignore，
# 现场机才有）。模型离线时跳过，不构造假模型。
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
