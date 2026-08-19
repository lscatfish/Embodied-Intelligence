"""gap 日志归因测试：重连后首个包不计 gap；连接内 gap>0.5 标注"连接内卡顿"。

背景：原先 on_bridge_pcm 用单一 _last_chunk_ts，重连后首个包会算出"距上个连接最后
一个包"的巨大 gap（如 379s），与真实卡顿混淆。重连死窗应由 Bridge disconnected/
connected 日志记录，gap 只报连接内卡顿。
"""

from __future__ import annotations

import time

import numpy as np
import pytest
from loguru import logger

from embodied_agent.speech.pc_service import SpeechPipeline


@pytest.fixture
def pipeline(dummy_speech_config, engine_env):
    mocks, bus = engine_env
    mocks["session"].push_chunk.return_value = "silence"
    mocks["session"].get_audio.return_value = np.zeros(16000, dtype=np.float32)
    pipe = SpeechPipeline(dummy_speech_config, bus)
    # 跳过唤醒 + 抑制 VAD（设未来时间），让 on_bridge_pcm 走完 gap 逻辑后直接 return
    pipe._wakeup_enabled = False
    pipe._vad_suppress_until = time.monotonic() + 1000.0
    yield pipe


class TestGapAttribution:
    @pytest.mark.asyncio
    async def test_first_chunk_after_connect_no_gap(self, pipeline) -> None:
        """连接后首个包（_last_chunk_ts==0）不计 gap。"""
        pipe = pipeline
        pipe._last_chunk_ts = 0.0  # 模拟刚连接
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
        try:
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)
        finally:
            logger.remove(sink_id)
        assert not any("chunk gap" in m for m in messages)
        assert pipe._last_chunk_ts > 0.0

    @pytest.mark.asyncio
    async def test_intra_connection_gap_logged_with_attribution(self, pipeline) -> None:
        """连接内 gap>0.5 打警告并标注"连接内卡顿"。"""
        pipe = pipeline
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
        try:
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)  # 首个包建立基准
            # 模拟连接内卡顿：把基准往前拨 1s
            pipe._last_chunk_ts = time.monotonic() - 1.0
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)
        finally:
            logger.remove(sink_id)
        assert any("chunk gap" in m and "连接内卡顿" in m for m in messages)

    @pytest.mark.asyncio
    async def test_small_gap_no_warning(self, pipeline) -> None:
        """连接内 gap<0.5 不打警告。"""
        pipe = pipeline
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
        try:
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)  # 紧随其后，gap 极小
        finally:
            logger.remove(sink_id)
        assert not any("chunk gap" in m for m in messages)
