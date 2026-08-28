# SPDX-License-Identifier: Apache-2.0
"""盒子端推理管线测试：本地音频输入/输出路径 + 唤醒→VAD→ASR→TTS 事件链。

铺平包（deploy/linux/speech_dist）通过 sys.path 引入，mock 全部推理引擎，
只验证外部行为：事件发布与本地播放路径（先例：tests/speech/test_playback_send.py）。
"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

_SPEECH_DIST = Path(__file__).resolve().parents[3] / "deploy" / "linux" / "speech_dist"
if str(_SPEECH_DIST) not in sys.path:
    sys.path.insert(0, str(_SPEECH_DIST))

import pc_service as box_pc  # noqa: E402
from protocol import TtsRequest  # noqa: E402


class FakePlayback:
    """LocalPlayback 替身：send_playback 立即成功并回执。"""

    def __init__(self) -> None:
        self._seq = 0
        self.send_playback = AsyncMock()
        self.wait_playback_done = AsyncMock(return_value=True)
        self.cancel_playback = AsyncMock()
        self.close = AsyncMock()

    def next_playback_seq(self) -> int:
        self._seq += 1
        return self._seq

    def mark_all_done(self) -> None:
        pass

    def on_playback_done(self, seq) -> None:
        pass


@pytest.fixture
def pipeline(tmp_path):
    speech_assets_dir = tmp_path / "speech_assets"
    speech_assets_dir.mkdir()
    with wave.open(str(speech_assets_dir / "not_clear.wav"), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(np.zeros(1600, dtype=np.int16).tobytes())
    config = box_pc.SpeechConfig(
        _env_file=None,
        keyword_model_path=tmp_path / "dummy.table",
        vad_model_path=tmp_path / "dummy.onnx",
        asr_model_dir=tmp_path / "asr",
        tts_model_path=tmp_path / "dummy_tts.onnx",
        wakeup_reply_path=None,
        assets_dir=speech_assets_dir,
    )
    mock_bus = MagicMock()
    mock_bus.publish = AsyncMock()
    with (
        patch.object(box_pc, "create_wake_word_engine", return_value=MagicMock()),
        patch.object(box_pc, "Qwen3ASR", return_value=MagicMock()),
        patch.object(box_pc, "PiperTTS", return_value=MagicMock()),
        patch.object(box_pc, "RealtimeSession", return_value=MagicMock()),
        patch.object(box_pc, "CaptureAudioIO", return_value=MagicMock()),
        patch.object(box_pc, "LocalPlayback", return_value=FakePlayback()),
    ):
        pipe = box_pc.SpeechPipeline(config, mock_bus)
        yield pipe, mock_bus


class TestLocalTts:
    """盒子端 TTS：合成 → 本地播放 → tts.finished 事件。"""

    @pytest.mark.asyncio
    async def test_tts_plays_locally_and_publishes_events(self, pipeline):
        pipe, mock_bus = pipeline
        pipe.tts.synthesize = MagicMock(return_value=(np.zeros(16000, dtype=np.int16), 16000))

        req = TtsRequest(request_id="r-box-1", text="测试播报")
        resp = await pipe.do_agent_tts(req)

        assert resp.ok is True
        assert resp.result_digest["tts_source"] == "box_speech_service"
        assert resp.result_digest["played"] is True
        pipe.playback.send_playback.assert_awaited_once()
        pipe.playback.wait_playback_done.assert_awaited_once()
        events = [c.args[0].event for c in mock_bus.publish.await_args_list]
        assert "tts.started" in events
        assert "tts.finished" in events

    @pytest.mark.asyncio
    async def test_prebuilt_asset_resolves_pc_windows_path_in_box_assets(self, pipeline, tmp_path, monkeypatch):
        """PC 传来的 Windows 路径必须映射到盒端自己的固定语音目录。"""
        pipe, _ = pipeline
        monkeypatch.chdir(tmp_path)

        req = TtsRequest(request_id="r-box-file", text=r"__file__:assets\speech\not_clear.wav")
        resp = await pipe.do_agent_tts(req)

        assert resp.ok is True
        pipe.playback.send_playback.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_tts_playback_done_extends_vad_suppress(self, pipeline):
        """真实播完后追加 VAD 抑制窗口，兜底喇叭回声尾音（issue #237 bug 2）。

        播放前按 duration 提前算的窗口可能早于实际播完回归，回声漏进 VAD 会被
        ASR 解码成乱码；wait_playback_done 成功后必须把 _vad_suppress_until 延长到未来。
        """
        pipe, _ = pipeline
        pipe.tts.synthesize = MagicMock(return_value=(np.zeros(16000, dtype=np.int16), 16000))

        req = TtsRequest(request_id="r-box-echo", text="播报一段内容")
        resp = await pipe.do_agent_tts(req)

        assert resp.ok is True
        assert pipe.vad_suppress_until >= time.monotonic() + 0.4

    @pytest.mark.asyncio
    async def test_wakeup_reply_playback_done_extends_vad_suppress(self, pipeline, tmp_path):
        """唤醒应答真实播完后同样追加抑制窗口（issue #237 bug 2）。

        应答是预合成短音，若按预期时长提前算抑制窗口，实际播完回归时窗口已过期，
        应答回声会被 VAD 当成命令采集。播放完成后必须把 vad_suppress_until 延长到未来。
        """
        pipe, _ = pipeline
        pipe.load_wakeup_reply(str(tmp_path / "speech_assets" / "not_clear.wav"))

        await pipe.play_wakeup_reply()

        assert pipe.playback.wait_playback_done.await_count == 1
        assert pipe.vad_suppress_until >= time.monotonic() + 0.4


class TestWakeupAsrChain:
    """唤醒 → VAD 语音段 → ASR 文本 → asr.final 事件。"""

    @pytest.mark.asyncio
    async def test_wakeup_then_asr_final(self, pipeline):
        pipe, mock_bus = pipeline
        pipe.wake.process = MagicMock(side_effect=[0, -1])  # 第一块命中唤醒
        pipe.session.push_chunk = MagicMock(return_value="speech_end")
        pipe.session.get_audio = MagicMock(return_value=np.zeros(16000, dtype=np.float32))
        pipe.asr.decode = MagicMock(return_value="开始任务一")

        chunk = np.zeros(1600, dtype=np.int16).tobytes()
        await pipe.on_bridge_pcm(chunk)
        await pipe.on_bridge_pcm(chunk)

        events = [c.args[0] for c in mock_bus.publish.await_args_list]
        kinds = [e.event for e in events]
        assert "wakeup.detected" in kinds
        asr_evt = next(e for e in events if e.event == "asr.final")
        assert asr_evt.text == "开始任务一"
        assert asr_evt.input_mode == "live_capture"
        # 处理后重新武装唤醒
        assert pipe.wakeup_enabled is True

    @pytest.mark.asyncio
    async def test_capture_loop_feeds_local_mic(self, pipeline):
        """run_audio_capture：本地麦克风采集块直接进入管线（唤醒引擎收到 int16 数据）。"""
        pipe, _ = pipeline

        class FakeAudio:
            def __init__(self):
                self.started = False

            def start(self):
                self.started = True

            def stop(self):
                self.started = False

            async def capture_iter(self):
                yield np.zeros(1600, dtype=np.int16)

        fake_audio = FakeAudio()
        pipe.audio = fake_audio
        pipe.wake.process = MagicMock(return_value=-1)

        await pipe.run_audio_capture()

        assert fake_audio.started is False  # finally 中已停止
        assert pipe.wake.process.call_count == 1
        pcm_arg = pipe.wake.process.call_args[0][0]
        assert pcm_arg.dtype == np.int16
