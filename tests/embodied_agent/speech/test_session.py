# SPDX-License-Identifier: Apache-2.0
"""RealtimeSession tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from embodied_agent.speech.pc.session import RealtimeSession


def _make_session(vad_path: Path, threshold: float = 0.99) -> RealtimeSession:
    fake_session = MagicMock()
    fake_session.run.return_value = [np.zeros((1, 1)), np.zeros((2, 1, 64)), np.zeros((2, 1, 64))]
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        return RealtimeSession(vad_path, threshold=threshold)


def _recording_session(
    vad_path: Path,
    threshold: float = 0.5,
    min_speech_ms: int = 32,
    min_silence_ms: int = 800,
    prob_of: Callable[[np.ndarray], float] = lambda window: 0.99,
) -> tuple[RealtimeSession, list[np.ndarray]]:
    """构造带窗口记录的 VAD fake：按 ``prob_of(window)`` 出概率，逐窗捕获喂给 VAD 的输入。"""
    windows: list[np.ndarray] = []
    fake_session = MagicMock()

    def _run(_fetch, feed):
        window = feed["input"].reshape(-1).copy()
        windows.append(window)
        return (np.array([[prob_of(window)]]), np.zeros((2, 1, 64)), np.zeros((2, 1, 64)))

    fake_session.run.side_effect = _run
    with patch("embodied_agent.speech.pc.vad.ort.InferenceSession", return_value=fake_session):
        sess = RealtimeSession(
            vad_path, threshold=threshold, min_speech_ms=min_speech_ms, min_silence_ms=min_silence_ms
        )
    return sess, windows


def test_session_reset_clears_state(tmp_path: Path) -> None:
    sess = _make_session(tmp_path / "dummy.onnx")
    sess.buffer = [np.zeros(10)]
    sess.speaking = True
    sess.reset()
    assert not sess.speaking
    assert sess.buffer == []
    assert len(sess.residual) == 0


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


def test_session_asr_buffer_free_of_padding_zeros(tmp_path: Path) -> None:
    """issue #1054：1600 样本块按 1024 窗切分，尾窗不得补零进入 ASR 缓冲。

    修复前每 100ms 块向缓冲注入 448 个零样本（占真实样本 28%），缓冲长度虚高 1.28×。
    """
    sess, _windows = _recording_session(tmp_path / "dummy.onnx")
    chunk_count = 5
    for _ in range(chunk_count):
        sess.push_chunk(np.full(1600, 0.5, dtype=np.float32))
    audio = sess.get_audio()
    full_window_samples = (chunk_count * 1600) // 1024 * 1024
    assert len(audio) == full_window_samples
    assert np.all(audio != 0.0)


def test_session_vad_windows_match_input_stream(tmp_path: Path) -> None:
    """issue #1054：喂给 VAD 的窗口序列与输入流逐样本对齐（满窗、无补零、无重复/丢失）。"""
    sess, windows = _recording_session(tmp_path / "dummy.onnx")
    stream = (np.arange(4800, dtype=np.float32) + 1.0) * 0.001  # 每样本唯一且非零
    for i in range(0, len(stream), 1600):
        sess.push_chunk(stream[i : i + 1600])
    assert all(len(w) == 1024 for w in windows)
    fed = np.concatenate(windows)
    full = len(stream) // 1024 * 1024
    assert np.array_equal(fed, stream[:full])


def test_session_silence_stop_matches_min_silence_ms(tmp_path: Path) -> None:
    """issue #1054：触发判停所需的墙钟静音时长与 min_silence_ms 配置一致。

    修复前静音计数含补零膨胀（每 100ms 块计 2048 样本），800ms 配置约 700ms 即停。
    """
    sess, _windows = _recording_session(
        tmp_path / "dummy.onnx",
        min_speech_ms=32,
        min_silence_ms=800,
        prob_of=lambda window: 0.99 if window[0] > 0 else 0.0,
    )
    sess.push_chunk(np.full(1600, 0.5, dtype=np.float32))
    sess.push_chunk(np.full(1600, 0.5, dtype=np.float32))
    silent_chunks = 0
    for _ in range(20):
        silent_chunks += 1
        if sess.push_chunk(np.zeros(1600, dtype=np.float32)) == "speech_end":
            break
    else:
        pytest.fail("20 块静音内未触发 speech_end")
    assert silent_chunks >= 800 // 100
