"""ASR 卸载 GPU 闸门测试：GPU 忙时推迟卸载，闲时才释放（防 304s 冻结事故复发）。"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.gpu import gpu_utilization_percent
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
        asr_idle_unload_s=0.05,
        asr_unload_retry_s=0.05,
    )
    mock_asr = MagicMock()
    mock_asr.init_asr_engine.return_value = True
    with (
        patch("embodied_agent.speech.pc_service.create_wake_word_engine", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.Qwen3ASR", return_value=mock_asr),
        patch("embodied_agent.speech.pc_service.PiperTTS", return_value=MagicMock()),
        patch("embodied_agent.speech.pc_service.RealtimeSession", return_value=MagicMock()),
    ):
        yield SpeechPipeline(config, MagicMock()), mock_asr


class TestGpuUtilizationQuery:
    def test_parses_max_of_multiple_gpus(self):
        fake = MagicMock()
        fake.stdout = "12\n45\n"
        with patch("embodied_agent.speech.gpu.subprocess.run", return_value=fake):
            assert gpu_utilization_percent() == 45

    def test_failure_returns_none(self):
        with patch("embodied_agent.speech.gpu.subprocess.run", side_effect=OSError("no nvidia-smi")):
            assert gpu_utilization_percent() is None

    def test_empty_output_returns_none(self):
        fake = MagicMock()
        fake.stdout = ""
        with patch("embodied_agent.speech.gpu.subprocess.run", return_value=fake):
            assert gpu_utilization_percent() is None


class TestUnloadGate:
    @pytest.mark.asyncio
    async def test_busy_gpu_postpones_unload_until_idle(self, pipeline):
        pipe, mock_asr = pipeline
        with patch(
            "embodied_agent.speech.pc_service.gpu_utilization_percent",
            side_effect=[80, 60, 5],  # 忙、忙、闲
        ) as mock_util:
            pipe._schedule_asr_unload()
            await asyncio.sleep(0.5)

        assert mock_util.call_count == 3  # 前两次推迟，第三次放行
        mock_asr.unload.assert_called_once()

    @pytest.mark.asyncio
    async def test_query_failure_unloads_immediately(self, pipeline):
        pipe, mock_asr = pipeline
        with patch("embodied_agent.speech.pc_service.gpu_utilization_percent", return_value=None):
            pipe._schedule_asr_unload()
            await asyncio.sleep(0.2)
        mock_asr.unload.assert_called_once()  # 查询失败按空闲处理（保持旧行为）

    @pytest.mark.asyncio
    async def test_new_decode_cancels_pending_unload(self, pipeline):
        pipe, mock_asr = pipeline
        with patch("embodied_agent.speech.pc_service.gpu_utilization_percent", return_value=90):
            pipe._schedule_asr_unload()
            await asyncio.sleep(0.15)  # 已进入"GPU 忙推迟"循环
            pipe._decode_seq += 1  # 模拟新的解码活动
            await asyncio.sleep(0.2)
        mock_asr.unload.assert_not_called()

    @pytest.mark.asyncio
    async def test_config_defaults(self):
        config = SpeechConfig(_env_file=None)
        assert config.asr_idle_unload_s == 2.0
        assert config.asr_unload_gpu_threshold == 20
        assert config.asr_unload_retry_s == 10.0
