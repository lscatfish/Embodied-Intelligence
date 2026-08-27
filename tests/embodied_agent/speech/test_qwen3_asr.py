# SPDX-License-Identifier: Apache-2.0
"""Qwen3-ASR tests."""

from __future__ import annotations

import os

import numpy as np
import pytest

from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR


# skipif 登记（#686，环境在线性）：守卫条件 = 环境变量 AUBO_SPEECH_ASR_MODEL_DIR
# 已设置且目录存在；依赖资源 = Qwen3-ASR 模型目录（现场机部署才有，不入库）。
# 模型离线时跳过，不构造假模型。
@pytest.mark.skipif(
    not (os.getenv("AUBO_SPEECH_ASR_MODEL_DIR") and os.path.exists(os.getenv("AUBO_SPEECH_ASR_MODEL_DIR"))),
    reason="ASR model not available",
)
def test_qwen3_asr_decode() -> None:
    asr = Qwen3ASR(os.environ["AUBO_SPEECH_ASR_MODEL_DIR"])
    waveform = np.zeros(8000, dtype=np.float32)
    text = asr.decode(waveform)
    assert isinstance(text, str)
