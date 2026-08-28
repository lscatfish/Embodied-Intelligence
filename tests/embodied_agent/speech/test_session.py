# SPDX-License-Identifier: Apache-2.0
"""RealtimeSession tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from embodied_agent.speech.pc.session import RealtimeSession


def _make_session(vad_path: Path, threshold: float = 0.99) -> RealtimeSession:
    fake_session = MagicMock()
    fake_session.run.return_value = [np.zeros((1, 1)), np.zeros((2, 1, 64)), np.zeros((2, 1, 64))]
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        return RealtimeSession(vad_path, threshold=threshold)


def test_session_reset_clears_state(tmp_path: Path) -> None:
    sess = _make_session(tmp_path / "dummy.onnx")
    sess.buffer = [np.zeros(10)]
    sess.speaking = True
    sess.reset()
    assert not sess.speaking
    assert sess.buffer == []


def test_session_listening_on_silence(tmp_path: Path) -> None:
    sess = _make_session(tmp_path / "dummy.onnx")
    chunk = np.zeros(1600, dtype=np.float32)
    status = sess.push_chunk(chunk)
    assert status == "listening"


def test_session_detects_speech_start(tmp_path: Path) -> None:
    fake_session = MagicMock()
    fake_session.run.return_value = [np.array([[0.99]]), np.zeros((2, 1, 64)), np.zeros((2, 1, 64))]
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        sess = RealtimeSession(tmp_path / "dummy.onnx", threshold=0.5, min_speech_ms=32)
    chunk = np.ones(1600, dtype=np.float32) * 0.5
    status = sess.push_chunk(chunk)
    assert status == "speech_start"


def test_session_detects_speech_end(tmp_path: Path) -> None:
    fake_session = MagicMock()
    # First call speech, then silence
    values = [np.array([[0.99]]), np.array([[0.0]])]
    fake_session.run.side_effect = [(values[i % 2], np.zeros((2, 1, 64)), np.zeros((2, 1, 64))) for i in range(20)]
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        sess = RealtimeSession(tmp_path / "dummy.onnx", threshold=0.5, min_speech_ms=32, min_silence_ms=64)
    chunk = np.ones(2048, dtype=np.float32) * 0.5
    sess.push_chunk(chunk)
    status = sess.push_chunk(np.zeros(2048, dtype=np.float32))
    assert status == "speech_end"
