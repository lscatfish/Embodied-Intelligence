# SPDX-License-Identifier: Apache-2.0
"""tests/embodied_agent/speech 共享 fixture：dummy 模型文件与 4 引擎 mock 块（消除多文件重复样板）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from embodied_agent.speech.config import SpeechConfig


@pytest.fixture
def dummy_speech_config(tmp_path) -> SpeechConfig:
    """构造指向 dummy 模型文件的 SpeechConfig，并创建占位模型文件。"""
    config = SpeechConfig(
        _env_file=None,
        keyword_model_path=tmp_path / "dummy.table",
        vad_model_path=tmp_path / "dummy.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "dummy_tts.onnx",
        wakeup_reply_path=None,
    )
    (tmp_path / "dummy.table").touch()
    (tmp_path / "dummy.onnx").touch()
    (tmp_path / "dummy_tts.onnx").touch()
    (tmp_path / "asr").mkdir()
    return config


@pytest.fixture
def engine_env():
    """SpeechPipeline 的 4 个引擎 mock + 事件总线；patch 在 fixture 生命周期内保持生效。

    返回 (mocks, bus)：mocks 按 "wake"/"asr"/"tts"/"session" 索引，测试可在
    fixture 内设置行为（如 ``mocks["asr"].decode.return_value = ...``）。
    """
    mocks = {"wake": MagicMock(), "asr": MagicMock(), "tts": MagicMock(), "session": MagicMock()}
    bus = MagicMock()
    bus.publish = AsyncMock()
    with (
        patch("embodied_agent.speech.pc.pc_service.create_wake_word_engine", return_value=mocks["wake"]),
        patch("embodied_agent.speech.pc.pc_service.Qwen3ASR", return_value=mocks["asr"]),
        patch("embodied_agent.speech.pc.pc_service.PiperTTS", return_value=mocks["tts"]),
        patch("embodied_agent.speech.pc.pc_service.RealtimeSession", return_value=mocks["session"]),
    ):
        yield mocks, bus
