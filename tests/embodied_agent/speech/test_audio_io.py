# SPDX-License-Identifier: Apache-2.0
"""Audio I/O tests."""

from __future__ import annotations

import numpy as np
import pytest

from embodied_agent.speech.audio_io import AudioIO, CaptureAudioIO


@pytest.mark.asyncio
async def test_audio_io_playback_callback() -> None:
    aio = AudioIO(sample_rate=16000, blocksize=400, channels=1, dtype="int16")
    await aio.play(np.arange(200, dtype=np.int16))
    out = np.zeros((400, 1), dtype=np.int16)
    aio.playback_callback(out, 400, None, None)
    assert out[0, 0] == 0
    assert out[199, 0] == 199
    assert out[200, 0] == 0


@pytest.mark.asyncio
async def test_audio_io_clear_playback() -> None:
    aio = AudioIO(sample_rate=16000, blocksize=400, channels=1, dtype="int16")
    await aio.play(np.arange(100, dtype=np.int16))
    assert aio.play_queue_size == 1
    aio.clear_playback()
    assert aio.play_queue_size == 0


def test_capture_audio_io_stores_config() -> None:
    cap = CaptureAudioIO(sample_rate=16000, blocksize=1600, channels=1, dtype="int16")
    assert cap.sample_rate == 16000
    assert cap.blocksize == 1600
    assert cap.channels == 1
    assert cap.dtype == "int16"
