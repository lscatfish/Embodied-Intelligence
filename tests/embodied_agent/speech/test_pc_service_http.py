# SPDX-License-Identifier: Apache-2.0
"""PC speech service HTTP tests."""

from __future__ import annotations

import asyncio
import wave
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from embodied_agent.speech.pc.pc_service import create_app


@pytest.fixture
def client(tmp_path, dummy_speech_config, engine_env):
    mocks, _ = engine_env
    mocks["wake"].frame_length = 1600
    mocks["wake"].process.return_value = -1
    mocks["asr"].init_asr_engine.return_value = True
    # /v1/tts 成功契约：TTS 引擎假 I/O（固定 PCM，Piper 合成被 mock 掉），
    # 使 do_agent_tts 走通成功路径而非异常兜底（issue #1140：此前未配置
    # synthesize，MagicMock 返回值解包抛 ValueError 恒走 ok=False 兜底）
    mocks["tts"].synthesize.return_value = (np.zeros(1600, dtype=np.int16), 16000)
    (tmp_path / "asr" / "encoder.int8.onnx").touch()
    app = create_app(dummy_speech_config)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client_no_models(tmp_path, engine_env):
    """Client fixture with missing model files to test /health ready=false（固定 azure 引擎，避免本机 kws 模型目录干扰 keyword 检查）。"""
    from embodied_agent.speech.config import SpeechConfig

    config = SpeechConfig(
        wakeup_engine="azure",
        keyword_model_path=tmp_path / "missing.table",
        vad_model_path=tmp_path / "missing.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "missing_tts.onnx",
    )
    (tmp_path / "asr").mkdir()

    mocks, _ = engine_env
    mocks["wake"].frame_length = 1600
    mocks["wake"].process.return_value = -1
    mocks["asr"].init_asr_engine.return_value = True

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


def test_tts_endpoint_success_contract(client) -> None:
    """/v1/tts 成功契约：HTTP 200 + ok=True + result_digest 含时长/播放/来源字段。

    issue #1140：原 test_tts_endpoint_returns_response 断言 in (200, 503) 两可——
    client fixture 的 lifespan 已启动、_pipeline 恒非 None（503 分支不可达），且
    TTS 替身未配置 synthesize 导致恒走 do_agent_tts 异常兜底（ok=False），对成功
    契约零判别力。本用例锁定成功响应体；1600 样本 @16kHz = 100ms 顺带锁 duration 计算。
    """
    resp = client.post("/v1/tts", json={"request_id": "t1", "text": "hello"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["error_code"] == "OK"
    digest = data["result_digest"]
    assert digest["tool_name"] == "tts"
    assert digest["tts_source"] == "pc_speech_service"
    assert digest["spoken_text"] == "hello"
    assert digest["duration_ms"] == pytest.approx(100.0)
    assert digest["played"] is False


def test_tts_returns_503_when_pipeline_not_ready(dummy_speech_config) -> None:
    """/v1/tts 未就绪契约：_pipeline 为 None → 503 + SPEECH_SERVICE_UNAVAILABLE。

    issue #1140：原 in (200, 503) 断言在 client fixture 下 503 分支不可达（lifespan
    启动后 _pipeline 恒非 None）。本用例不进入 TestClient 上下文（避免 lifespan
    构造 pipeline），锁定 503 分支；与 /v1/asr 的 503 分支同构（pc_service.py）。
    """
    app = create_app(dummy_speech_config)
    client = TestClient(app)
    try:
        resp = client.post("/v1/tts", json={"request_id": "t3", "text": "hello"})
    finally:
        client.close()
    assert resp.status_code == 503
    data = resp.json()
    assert data["ok"] is False
    assert data["error_code"] == "SPEECH_SERVICE_UNAVAILABLE"
    assert data["result_digest"]["tool_name"] == "tts"


def test_file_tts_reads_wav_off_event_loop(client, tmp_path) -> None:
    """__file__: 预合成 WAV 读取经 run_in_executor 在 worker 线程执行（事件循环内不读盘）。

    issue #1056：修复前该分支同步 wave.open 读整段 WAV（与紧邻 synthesize 分支走 executor
    不一致）；修复后与 synthesize 分支对称。断言 wave.open 落在无 running loop 的线程。
    """
    from embodied_agent.speech.pc import pc_service

    pipeline = pc_service.get_pipeline()
    assets = tmp_path / "assets" / "speech"
    assets.mkdir(parents=True)
    with wave.open(str(assets / "card_failed.wav"), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(np.zeros(1600, dtype=np.int16).tobytes())
    pipeline.config.assets_dir = assets

    contexts: list[str] = []
    real_open = wave.open

    def spy_open(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            contexts.append("loop")
        except RuntimeError:
            contexts.append("thread")
        return real_open(*args, **kwargs)

    with patch("embodied_agent.speech.pc.pc_service.wave.open", side_effect=spy_open):
        resp = client.post(
            "/v1/tts",
            json={"request_id": "r-file", "text": r"__file__:C:\assets\speech\card_failed.wav"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert contexts == ["thread"]


def test_audio_bridge_accepts_pcm_and_hello(client) -> None:
    """Regression: /v1/audio must use Starlette receive loop (no async-for)."""
    from unittest.mock import AsyncMock

    from embodied_agent.speech.pc import pc_service

    pipeline = pc_service.get_pipeline()
    pipeline.on_bridge_pcm = AsyncMock()
    with client.websocket_connect("/v1/audio") as ws:
        ws.send_text('{"type": "hello", "device": "eai_box"}')
        ws.send_bytes(b"\x00" * 3200)
        ws.send_text("not a hello frame")
    pipeline.on_bridge_pcm.assert_awaited_with(b"\x00" * 3200)
