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
        wakeup_engine="azure",
        keyword_model_path=tmp_path / "dummy.table",
        vad_model_path=tmp_path / "dummy.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "dummy_tts.onnx",
    )
    (tmp_path / "dummy.table").touch()
    (tmp_path / "dummy.onnx").touch()
    (tmp_path / "dummy_tts.onnx").touch()
    (tmp_path / "asr").mkdir()
    (tmp_path / "asr" / "encoder.int8.onnx").touch()

    mock_wake = MagicMock()
    mock_wake.frame_length = 1600
    mock_wake.process.return_value = -1
    mock_asr = MagicMock()
    mock_asr.init_asr_engine.return_value = True
    mock_tts = MagicMock()
    mock_session = MagicMock()

    with (
        patch("embodied_agent.speech.pc_service.create_wake_word_engine", return_value=mock_wake),
        patch("embodied_agent.speech.pc_service.Qwen3ASR", return_value=mock_asr),
        patch("embodied_agent.speech.pc_service.PiperTTS", return_value=mock_tts),
        patch("embodied_agent.speech.pc_service.RealtimeSession", return_value=mock_session),
    ):
        app = create_app(config)
        with TestClient(app) as test_client:
            yield test_client


@pytest.fixture
def client_no_models(tmp_path):
    """Client fixture with missing model files to test /health ready=false（固定 azure 引擎，避免本机 kws 模型目录干扰 keyword 检查）。"""
    config = SpeechConfig(
        wakeup_engine="azure",
        keyword_model_path=tmp_path / "missing.table",
        vad_model_path=tmp_path / "missing.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "missing_tts.onnx",
    )
    (tmp_path / "asr").mkdir()

    mock_wake = MagicMock()
    mock_wake.frame_length = 1600
    mock_wake.process.return_value = -1
    mock_asr = MagicMock()
    mock_asr.init_asr_engine.return_value = True
    mock_tts = MagicMock()
    mock_session = MagicMock()

    with (
        patch("embodied_agent.speech.pc_service.create_wake_word_engine", return_value=mock_wake),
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
    print("health response:", data)
    assert data["service"] == "pc_speech_service"
    assert data["ready"] is True


def test_health_not_ready(client_no_models) -> None:
    resp = client_no_models.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    print("health not ready response:", data)
    assert data["ready"] is False
    assert data["checks"]["keyword"] is False
    assert data["checks"]["vad"] is False
    assert data["checks"]["asr_encoder"] is False
    assert data["checks"]["tts"] is False


def test_tts_endpoint_returns_response(client) -> None:
    resp = client.post("/v1/tts", json={"request_id": "t1", "text": "hello"})
    assert resp.status_code in (200, 503)


def test_audio_bridge_accepts_pcm_and_hello(client) -> None:
    """Regression: /v1/audio must use Starlette receive loop (no async-for)."""
    from unittest.mock import AsyncMock

    from embodied_agent.speech import pc_service

    pc_service._pipeline.on_bridge_pcm = AsyncMock()
    with client.websocket_connect("/v1/audio") as ws:
        ws.send_text('{"type": "hello", "device": "eai_box"}')
        ws.send_bytes(b"\x00" * 3200)
        ws.send_text("not a hello frame")
    pc_service._pipeline.on_bridge_pcm.assert_awaited_with(b"\x00" * 3200)
