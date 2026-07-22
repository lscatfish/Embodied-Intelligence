"""Porcupine wake word tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import numpy as np

from embodied_agent.speech.engines.porcupine_wakeup import PorcupineWakeWord


@patch("embodied_agent.speech.engines.porcupine_wakeup.pvporcupine.create")
def test_process_frame(mock_create: MagicMock) -> None:
    mock_ppn = MagicMock()
    mock_ppn.sample_rate = 16000
    mock_ppn.frame_length = 512
    mock_ppn.process = MagicMock(return_value=0)
    mock_create.return_value = mock_ppn

    wake = PorcupineWakeWord("xiaoju.ppn")
    pcm = np.zeros(512, dtype=np.int16)
    idx = wake.process(pcm)
    assert idx == 0
    mock_ppn.process.assert_called_once()


@patch("embodied_agent.speech.engines.porcupine_wakeup.pvporcupine.create")
def test_process_short_frame_pads(mock_create: MagicMock) -> None:
    mock_ppn = MagicMock()
    mock_ppn.sample_rate = 16000
    mock_ppn.frame_length = 512
    mock_ppn.process = MagicMock(return_value=-1)
    mock_create.return_value = mock_ppn

    wake = PorcupineWakeWord("xiaoju.ppn")
    idx = wake.process(np.zeros(300, dtype=np.int16))
    assert idx == -1
