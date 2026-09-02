# SPDX-License-Identifier: Apache-2.0
"""Qwen3-ASR tests."""

from __future__ import annotations

import io
import os

import numpy as np
import pytest

from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR

# ─── 失败可见性（issue #1058）：初始化失败不再静默吞掉 ───


class _FailingOfflineRecognizer:
    """伪造 sherpa-onnx OfflineRecognizer：from_qwen3_asr 抛异常模拟初始化失败（如 CUDA OOM/模型缺失）。"""

    @classmethod
    def from_qwen3_asr(cls, **kwargs):
        raise RuntimeError("mock: CUDA out of memory")


class _FakeSherpaOnnxFailing:
    OfflineRecognizer = _FailingOfflineRecognizer


@pytest.fixture
def failing_asr(monkeypatch):
    """构造 sherpa-onnx 初始化必然失败的 Qwen3ASR（无需真实模型文件）。"""
    import embodied_agent.speech.engines.qwen3_asr as qwen3_asr_mod

    monkeypatch.setattr(qwen3_asr_mod, "sherpa_onnx", _FakeSherpaOnnxFailing())
    return qwen3_asr_mod.Qwen3ASR("nonexistent-model-dir")


class TestAsrFailureVisibility:
    def test_init_failure_is_observable(self, failing_asr):
        """初始化失败不再静默：init_asr_engine 返回 False 且 is_loaded 为 False。"""
        assert failing_asr.init_asr_engine() is False
        assert failing_asr.is_loaded is False

    def test_init_failure_logs_warning(self, failing_asr):
        """初始化失败留 warning 日志（不再无迹可寻）。"""
        from loguru import logger as loguru_logger

        stream = io.StringIO()
        sink_id = loguru_logger.add(stream, level="WARNING", format="{message}")
        try:
            failing_asr.init_asr_engine()
        finally:
            loguru_logger.remove(sink_id)
        assert "Qwen3ASR init failed" in stream.getvalue()

    def test_decode_returns_empty_and_unloaded_on_failure(self, failing_asr):
        """decode 在初始化失败时返回空串且 is_loaded 保持 False（服务层据此发布 asr.failed）。"""
        text = failing_asr.decode(np.zeros(8000, dtype=np.float32))
        assert text == ""
        assert failing_asr.is_loaded is False


# skipif 登记（#686，环境在线性）：守卫条件 = 环境变量 AUBO_SPEECH_ASR_MODEL_DIR
# 已设置且目录存在；依赖资源 = Qwen3-ASR 模型目录（现场机部署才有，不入库）。
# 模型离线时跳过，不构造假模型。
@pytest.mark.skipif(
    not (os.getenv("AUBO_SPEECH_ASR_MODEL_DIR") and os.path.exists(os.getenv("AUBO_SPEECH_ASR_MODEL_DIR"))),
    reason="ASR model not available",
)
def test_qwen3_asr_decode() -> None:
    asr = Qwen3ASR(os.environ["AUBO_SPEECH_ASR_MODEL_DIR"])
    waveform = np.zeros(8000, dtype=np.float32)
    text = asr.decode(waveform)
    assert isinstance(text, str)
