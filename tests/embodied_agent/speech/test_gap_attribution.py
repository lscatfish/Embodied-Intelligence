# SPDX-License-Identifier: Apache-2.0
"""gap 日志归因测试：重连后首个包不计 gap；连接内 gap>0.5 标注"连接内卡顿"。

背景：原先 on_bridge_pcm 用单一 _last_chunk_ts，重连后首个包会算出"距上个连接最后
一个包"的巨大 gap（如 379s），与真实卡顿混淆。重连死窗应由 Bridge disconnected/
connected 日志记录，gap 只报连接内卡顿。

时钟注入（issue #790 波 2）：构造传 monotonic 假时钟控制块间 gap，不再预置
_last_chunk_ts；wakeup_enabled=False 预置跳过唤醒检测，on_bridge_pcm 走完 gap
逻辑后进入 VAD（session 已 mock 为 silence，无副作用）。
"""

from __future__ import annotations

import numpy as np
import pytest
from loguru import logger

from embodied_agent.speech.pc.pc_service import SpeechPipeline


class FakeClock:
    """受控单调时钟：advance 拨快时间，控制块间 gap。"""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, dt: float) -> None:
        self.now += dt


@pytest.fixture
def pipeline(dummy_speech_config, engine_env):
    mocks, bus = engine_env
    mocks["session"].push_chunk.return_value = "silence"
    mocks["session"].get_audio.return_value = np.zeros(16000, dtype=np.float32)
    clock = FakeClock()
    # wakeup_enabled=False：跳过唤醒检测（默认 wake mock 的 process 恒真值，会误判命中）
    pipe = SpeechPipeline(dummy_speech_config, bus, wakeup_enabled=False, monotonic=clock)
    yield pipe, clock


class TestGapAttribution:
    @pytest.mark.asyncio
    async def test_first_chunk_after_connect_no_gap(self, pipeline) -> None:
        """连接后首个包（last_chunk_ts==0）不计 gap。"""
        pipe, clock = pipeline
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
        try:
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)
        finally:
            logger.remove(sink_id)
        assert not any("chunk gap" in m for m in messages)
        assert pipe.last_chunk_ts > 0.0

    @pytest.mark.asyncio
    async def test_intra_connection_gap_logged_with_attribution(self, pipeline) -> None:
        """连接内 gap>0.5 打警告并标注"连接内卡顿"。"""
        pipe, clock = pipeline
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
        try:
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)  # 首个包建立基准
            clock.advance(2.0)  # 模拟连接内卡顿：把时钟往前拨 2s
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)
        finally:
            logger.remove(sink_id)
        assert any("chunk gap" in m and "连接内卡顿" in m for m in messages)

    @pytest.mark.asyncio
    async def test_small_gap_no_warning(self, pipeline) -> None:
        """连接内 gap<0.5 不打警告。"""
        pipe, clock = pipeline
        messages: list[str] = []
        sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
        try:
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)
            await pipe.on_bridge_pcm(b"\x00\x00" * 1600)  # 时钟未拨动，gap 极小
        finally:
            logger.remove(sink_id)
        assert not any("chunk gap" in m for m in messages)
