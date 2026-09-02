# SPDX-License-Identifier: Apache-2.0
"""ASR 解码后先卸载再返回结果的测试（保险方案：卸载阻塞只表现为识别慢，不再卡死 TTS/播报）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.pc.pc_service import SpeechPipeline


@pytest.fixture
def pipeline(dummy_speech_config, engine_env):
    mocks, bus = engine_env
    config = dummy_speech_config.model_copy(update={"asr_idle_unload_s": 1.0})  # 启用解码后卸载
    mocks["asr"].init_asr_engine.return_value = True
    mocks["asr"].decode.return_value = "开始任务一"
    # 模拟真实卸载：unload() 销毁识别器、is_loaded 随之置 False（对齐 Qwen3ASR.unload 语义），
    # 使「is_loaded 读取须在 unload_asr 之前」的顺序成为可锁定的不变量（PR #1281 评审 P2）。
    mocks["asr"].unload.side_effect = lambda: setattr(mocks["asr"], "is_loaded", False)
    mocks["session"].push_chunk.return_value = "speech_end"
    mocks["session"].get_audio.return_value = np.zeros(16000, dtype=np.float32)
    # wakeup_enabled=False：跳过唤醒检测，直接走 VAD/ASR 路径
    pipe = SpeechPipeline(config, bus, wakeup_enabled=False)
    yield pipe, mocks["asr"], bus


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
            await pipe.unload_asr()
            loop.run_in_executor.assert_called_once()
            assert loop.run_in_executor.call_args.args[1] == mock_asr.unload

    def test_config_defaults(self):
        config = SpeechConfig(_env_file=None)
        assert config.asr_idle_unload_s == 0.0  # 默认禁用卸载（显存常驻），>0 启用解码后先卸载再返回


class TestAsrFailureVisibility:
    """ASR 引擎失败不再静默吞掉：decode 空串 + 识别器未加载 → 发布 asr.failed（issue #1058）。

    与「正常空识别」（空串但识别器已加载 → asr.final）在服务层即可区分，失败对 Agent 侧可见。
    """

    @pytest.mark.asyncio
    async def test_engine_failure_publishes_asr_failed(self, pipeline):
        """decode 返空串 + is_loaded False = 引擎失败：只发布 asr.failed（error_code/retryable 归位）。"""
        pipe, mock_asr, mock_bus = pipeline
        mock_asr.decode.return_value = ""
        mock_asr.is_loaded = False

        await pipe.on_bridge_pcm(b"\x00\x00" * 1600)

        events = [c.args[0] for c in mock_bus.publish.await_args_list]
        assert len(events) == 1
        evt = events[0]
        assert evt.event == "asr.failed"
        assert evt.error_code == "ASR_ENGINE_UNAVAILABLE"
        assert evt.retryable is True
        assert evt.message
        # 失败后同样重新武装唤醒（与 asr.final 一致）
        assert pipe.wakeup_enabled is True

    @pytest.mark.asyncio
    async def test_normal_empty_recognition_stays_asr_final(self, pipeline):
        """空串但识别器已加载 = 正常空识别：照常发布 asr.final 空串，绝不发布 asr.failed。

        顺序锁定：is_loaded 必须在 unload_asr() 之前读取（pc_service.py:255-256）。
        卸载保险启用时 unload 会把 is_loaded 置 False，若读取挪到卸载之后，
        「正常空识别」会被误判为引擎失败、误发 asr.failed——本用例保证该变异必红。
        """
        pipe, mock_asr, mock_bus = pipeline
        mock_asr.decode.return_value = ""
        mock_asr.is_loaded = True

        await pipe.on_bridge_pcm(b"\x00\x00" * 1600)

        mock_asr.unload.assert_called_once()  # 卸载保险已启用（asr_idle_unload_s=1.0）
        assert mock_asr.is_loaded is False  # 卸载已销毁识别器：读取若挪到卸载后即为 False，将误判引擎失败
        events = [c.args[0] for c in mock_bus.publish.await_args_list]
        assert len(events) == 1
        evt = events[0]
        assert evt.event == "asr.final"  # 未误发 asr.failed
        assert evt.text == ""
