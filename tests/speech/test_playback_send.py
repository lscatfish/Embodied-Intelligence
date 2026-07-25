"""播放发送层测试：PCM 分片、单次 send 超时、整段重发（最多 3 次）、失败兜底。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.pc_service import SpeechPipeline
from embodied_agent.speech.protocol import TtsRequest


@pytest.fixture
def pipeline(tmp_path):
    config = SpeechConfig(
        _env_file=None,
        keyword_model_path=tmp_path / "dummy.table",
        vad_model_path=tmp_path / "dummy.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "dummy_tts.onnx",
        wakeup_reply_path=None,
    )
    mock_bus = MagicMock()
    mock_bus.publish = AsyncMock()
    with (
        patch("embodied_agent.speech.pc_service.create_wake_word_engine", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.Qwen3ASR", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.PiperTTS", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.RealtimeSession", return_value=MagicMock()),
    ):
        pipe = SpeechPipeline(config, mock_bus)
        pipe._SEND_RETRY_BACKOFF_S = 0.0  # 测试不等退避
        yield pipe, mock_bus


def _mock_ws() -> MagicMock:
    ws = MagicMock()
    ws.send_text = AsyncMock()
    ws.send_bytes = AsyncMock()
    ws.close = AsyncMock()
    return ws


class TestChunkedSend:
    @pytest.mark.asyncio
    async def test_pcm_split_into_16kb_chunks(self, pipeline):
        """300KB PCM 按 16KB 分片发送：19 片 + start/end 各一帧。"""
        pipe, _ = pipeline
        pipe.bridge_ws = _mock_ws()
        pcm = np.zeros(300 * 1024 // 2, dtype=np.int16)  # 307200B

        await pipe._send_pcm_to_bridge(pcm, 22050, seq=7)

        ws = pipe.bridge_ws
        assert ws.send_bytes.await_count == 19  # ceil(307200 / 16384)
        # 每片 ≤16KB，最后一片是余量
        sizes = [c.args[0].__len__() for c in ws.send_bytes.await_args_list]
        assert all(s <= 16 * 1024 for s in sizes)
        assert sum(sizes) == 307200
        # start/end 各一次，start 带 seq 与采样率
        assert ws.send_text.await_count == 2
        start_payload = ws.send_text.await_args_list[0].args[0]
        assert '"playback_start"' in start_payload and '"seq":7' in start_payload
        assert '"sample_rate":22050' in start_payload

    @pytest.mark.asyncio
    async def test_progress_logged_per_chunk(self, pipeline):
        pipe, _ = pipeline
        pipe.bridge_ws = _mock_ws()
        pcm = np.zeros(40 * 1024, dtype=np.int16)  # 80KB → 5 片
        messages: list[str] = []
        from loguru import logger

        sink_id = logger.add(lambda m: messages.append(str(m)), level="INFO")
        try:
            await pipe._send_pcm_to_bridge(pcm, 16000, seq=1)
        finally:
            logger.remove(sink_id)
        chunk_logs = [m for m in messages if "playback pcm chunk sent" in m]
        assert len(chunk_logs) == 5
        assert "81920/81920B" in chunk_logs[-1]


class TestSendRetry:
    @pytest.mark.asyncio
    async def test_timeout_retries_whole_sequence(self, pipeline):
        """第一次尝试的 PCM 片超时 → 整段重发（start 重发，box 端幂等重置）。"""
        pipe, _ = pipeline
        ws = _mock_ws()
        calls = {"n": 0}

        async def flaky_send(chunk):
            calls["n"] += 1
            if calls["n"] == 1:
                raise asyncio.TimeoutError  # 第一次尝试的第一片超时

        ws.send_bytes = AsyncMock(side_effect=flaky_send)
        pipe.bridge_ws = ws
        pcm = np.zeros(1024, dtype=np.int16)  # 2KB → 1 片

        await pipe._send_pcm_to_bridge(pcm, 16000, seq=3)

        # start 帧发了 2 次（每次尝试各一次）：start（片超时）→ start + end（成功）
        assert ws.send_text.await_count == 3
        assert calls["n"] == 2

    @pytest.mark.asyncio
    async def test_three_failures_close_connection_and_raise(self, pipeline):
        """3 次都超时：主动关闭 bridge 连接并抛异常。"""
        pipe, _ = pipeline
        ws = _mock_ws()
        ws.send_bytes = AsyncMock(side_effect=asyncio.TimeoutError)
        pipe.bridge_ws = ws
        pcm = np.zeros(1024, dtype=np.int16)

        with pytest.raises(asyncio.TimeoutError):
            await pipe._send_pcm_to_bridge(pcm, 16000, seq=9)

        assert ws.send_bytes.await_count == 3  # 每次尝试打到第一片就超时
        ws.close.assert_awaited_once()
        assert pipe.bridge_ws is None

    @pytest.mark.asyncio
    async def test_tts_failure_publishes_finished(self, pipeline):
        """发送彻底失败 → TtsResponse(ok=False) 且兜底发布 tts.finished（Agent 不白等 30s）。"""
        pipe, mock_bus = pipeline
        pipe.bridge_ws = _mock_ws()
        pipe.bridge_ws.send_bytes = AsyncMock(side_effect=asyncio.TimeoutError)
        pipe.tts.synthesize = MagicMock(return_value=(np.zeros(22050, dtype=np.int16), 22050))

        req = TtsRequest(request_id="r-fail", text="测试文本")
        resp = await pipe._do_agent_tts(req)

        assert resp.ok is False
        events = [c.args[0].event for c in mock_bus.publish.await_args_list]
        assert "tts.started" in events
        assert "tts.finished" in events  # 失败路径也必须发布，否则 Agent 等 30s
        finished = [c.args[0] for c in mock_bus.publish.await_args_list if c.args[0].event == "tts.finished"][0]
        assert finished.session_id == "r-fail"
