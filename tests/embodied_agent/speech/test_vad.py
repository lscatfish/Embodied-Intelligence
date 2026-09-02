# SPDX-License-Identifier: Apache-2.0
"""VAD tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from embodied_agent.speech.pc.vad import SileroVAD


def test_vad_state_shape(tmp_path: Path) -> None:
    fake_session = MagicMock()
    fake_session.run.return_value = [np.zeros((1, 1)), np.zeros((2, 1, 64)), np.zeros((2, 1, 64))]
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        vad = SileroVAD(tmp_path / "dummy.onnx")
    vad.reset()
    assert vad.h.shape == (2, 1, 64)
    assert vad.c.shape == (2, 1, 64)


def test_vad_call_returns_probability(tmp_path: Path) -> None:
    fake_session = MagicMock()
    fake_session.run.return_value = [np.array([[0.75]]), np.zeros((2, 1, 64)), np.zeros((2, 1, 64))]
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        vad = SileroVAD(tmp_path / "dummy.onnx")
    score = vad(np.zeros(1024, dtype=np.float32), sr=16000)
    assert score == pytest.approx(0.75)
