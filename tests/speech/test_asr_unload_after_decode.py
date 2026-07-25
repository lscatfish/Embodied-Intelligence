"""ASR 解码后先卸载再返回结果的测试（保险方案：卸载阻塞只表现为识别慢，不再卡死 TTS/播报）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.pc_service import SpeechPipeline


@pytest.fixture
def pipeline(tmp_path):
    config = SpeechConfig(
        _env_file=None,
        keyword_model_path=tmp_path / "dummy.table",
        vad_model_path=tmp_path / "dummy.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "dummy_tts.onnx",
        wakeup_reply_path=None,
        asr_idle_unload_s=1.0,  # 启用解码后卸载
    )
    mock_asr = MagicMock()
    mock_asr.init_asr_engine.return_value = True
    mock_asr.decode.return_value = "开始任务一"
    mock_session = MagicMock()
    mock_session.push_chunk.return_value = "speech_end"
    mock_session.get_audio.return_value = np.zeros(16000, dtype=np.float32)
    mock_bus = MagicMock()
    mock_bus.publish = AsyncMock()
    with (
        patch("embodied_agent.speech.pc_service.create_wake_word_engine", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.Qwen3ASR", return_value=mock_asr),
        patch("embodied_agent.speech.pc_service.PiperTTS", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.RealtimeSession", return_value=mock_session),
    ):
        pipe = SpeechPipeline(config, mock_bus)
        pipe._wakeup_enabled = False  # 跳过唤醒检测，直接走 VAD/ASR 路径
        yield pipe, mock_asr, mock_bus


class TestUnloadAfterDecode:
    @pytest.mark.asyncio
    async def test_unload_before_publish(self, pipeline):
        """识别结果发布前必须先完成显存卸载（顺序：decode → unload → publish）。"""
        pipe, mock_asr, mock_bus = pipeline
        order: list[str] = []
        mock_asr.unload.side_effect = lambda: order.append("unload")

        async def _publish(event):
            order.append("publish")

        mock_bus.publish.side_effect = _publish

        await pipe.on_bridge_pcm(b"\x00\x00" * 1600)

        mock_asr.decode.assert_called_once()
        mock_asr.unload.assert_called_once()
        assert order == ["unload", "publish"]
        event = mock_bus.publish.call_args.args[0]
        assert event.event == "asr.final"
        assert event.text == "开始任务一"

    @pytest.mark.asyncio
    async def test_unload_disabled_when_config_zero(self, pipeline):
        """asr_idle_unload_s=0：显存常驻，不卸载，结果照常发布。"""
        pipe, mock_asr, mock_bus = pipeline
        pipe.config.asr_idle_unload_s = 0.0

        await pipe.on_bridge_pcm(b"\x00\x00" * 1600)

        mock_asr.unload.assert_not_called()
        mock_bus.publish.assert_called_once()

    @pytest.mark.asyncio
    async def test_unload_runs_off_event_loop(self, pipeline):
        """卸载经 run_in_executor 执行（native 析构不直接占事件循环线程）。"""
        pipe, mock_asr, _ = pipeline
        with patch("asyncio.get_running_loop") as mock_loop:
            loop = MagicMock()
            loop.run_in_executor = AsyncMock()
            mock_loop.return_value = loop
            await pipe._unload_asr()
            loop.run_in_executor.assert_called_once()
            assert loop.run_in_executor.call_args.args[1] == mock_asr.unload

    def test_config_defaults(self):
        config = SpeechConfig(_env_file=None)
        assert config.asr_idle_unload_s == 0.0  # 默认禁用卸载（显存常驻），>0 启用解码后先卸载再返回
