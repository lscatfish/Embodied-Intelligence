"""PC speech service HTTP tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.pc_service import create_app


@pytest.fixture
def client(tmp_path):
    config = SpeechConfig(
        porcupine_keyword_path=tmp_path / "dummy.ppn",
        vad_model_path=tmp_path / "dummy.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "dummy_tts.onnx",
    )
    (tmp_path / "dummy.ppn").touch()
    (tmp_path / "dummy.onnx").touch()
    (tmp_path / "asr").mkdir()

    mock_wake = MagicMock()
    mock_wake.frame_length = 512
    mock_asr = MagicMock()
    mock_tts = MagicMock()
    mock_session = MagicMock()

    with (
        patch("embodied_agent.speech.pc_service.PorcupineWakeWord", return_value=mock_wake),
        patch("embodied_agent.speech.pc_service.Qwen3ASR", return_value=mock_asr),
        patch("embodied_agent.speech.pc_service.PiperTTS", return_value=mock_tts),
        patch("embodied_agent.speech.pc_service.RealtimeSession", return_value=mock_session),
    ):
        app = create_app(config)
        with TestClient(app) as test_client:
            yield test_client


def test_health(client) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["service"] == "pc_speech_service"
    assert data["ready"] is True


def test_tts_endpoint_returns_response(client) -> None:
    resp = client.post("/v1/tts", json={"request_id": "t1", "text": "hello"})
    assert resp.status_code in (200, 503)
