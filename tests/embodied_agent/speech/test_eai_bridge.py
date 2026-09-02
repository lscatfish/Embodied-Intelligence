# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX audio bridge tests."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

import pytest

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.eai_bridge import AplayPlayer, EaiAudioBridge
from embodied_agent.speech.protocol import PlaybackControl


def test_bridge_playing_snapshot_is_readonly() -> None:
    """playing 只读快照：初始为 False，且不可从外部置位（状态由 _recv_control 驱动）。"""
    config = SpeechConfig(pc_host="127.0.0.1", pc_port=0)
    bridge = EaiAudioBridge(config)
    assert bridge.playing is False
    with pytest.raises(AttributeError):
        bridge.playing = True


def test_aplay_player_buffers_and_cancels() -> None:
    player = AplayPlayer()
    player.start(sample_rate=16000, channels=1, sample_width=2)
    assert player.buffer_len == 0
    player.feed(b"1234")
    assert player.buffer_len == 4
    player.cancel()
    assert player.buffer_len == 0


def test_aplay_player_finishes_with_mock_aplay() -> None:
    player = AplayPlayer()
    mock_process = MagicMock()
    mock_process.poll.return_value = 0
    with patch("subprocess.Popen", return_value=mock_process) as mock_popen:
        player.start(sample_rate=16000, channels=1, sample_width=2)
        player.feed(b"\x00\x01\x02\x03")
        player.finish()
        assert player.buffer_len == 0
        mock_popen.assert_called_once()
        args = mock_popen.call_args[0][0]
        assert args[0] == "aplay"


@pytest.mark.asyncio
async def test_playback_end_finish_runs_off_event_loop() -> None:
    """playback_end 收口：finish 写 WAV + Popen 启动在 worker 线程执行（事件循环不冻结）。

    issue #1056：修复前 finish 在事件循环线程同步写盘 + fork/exec（20~300ms 阻塞，
    _send_mic/_heartbeat 全部停摆）；修复后经 asyncio.to_thread 移出。走公开 run() seam，
    WS/采集/子进程/日志推送全为 I/O 边界 fake，断言 Popen 落在无 running loop 的线程。
    """
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 0
    popen_contexts: list[str] = []

    def fake_popen(cmd, *args, **kwargs):
        try:
            asyncio.get_running_loop()
            popen_contexts.append("loop")
        except RuntimeError:
            popen_contexts.append("thread")
        return fake_proc

    class ScriptedWs:
        """async 可迭代 WS 替身：按脚本逐条产出消息，send 留痕。"""

        def __init__(self, messages: list) -> None:
            self._messages = list(messages)
            self.sent: list[str] = []

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self._messages:
                return self._messages.pop(0)
            raise StopAsyncIteration

        async def send(self, data) -> None:
            self.sent.append(data)

    ws = ScriptedWs(
        [
            PlaybackControl(
                type="playback_start", seq=7, sample_rate=16000, channels=1, sample_width=2
            ).model_dump_json(),
            b"\x00\x01\x02\x03",
            PlaybackControl(type="playback_end").model_dump_json(),
        ]
    )

    def fake_connect(_uri):  # websockets 16 的 connect 是同步函数返回 async 上下文管理器
        class _Ctx:
            async def __aenter__(self):
                return ws

            async def __aexit__(self, *exc):
                return False

        return _Ctx()

    class FakeAudio:
        def __init__(self) -> None:
            self.started = False

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.started = False

        async def capture_iter(self):
            if False:
                yield b""

    class FakeLogSink:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

        def __call__(self, message) -> None:
            pass

    config = SpeechConfig(
        _env_file=None,
        pc_host="127.0.0.1",
        pc_port=0,
        pc_http_port=0,
        bridge_target_host="127.0.0.1",
        log_ingest_port=0,
    )
    with (
        patch("embodied_agent.speech.eai_bridge.connect", side_effect=fake_connect),
        patch("embodied_agent.speech.eai_bridge.CaptureAudioIO", return_value=FakeAudio()),
        patch("embodied_agent.speech.eai_bridge.subprocess.Popen", side_effect=fake_popen),
        patch("embodied_agent.speech.eai_bridge._WsLogPushSink", FakeLogSink),
        patch("embodied_agent.speech.eai_bridge.logger.add", return_value=1),
    ):
        bridge = EaiAudioBridge(config)
        await bridge.run()

    # 等 _notify_playback_done 任务把 playback_done 回执送出去
    await asyncio.sleep(0.05)
    assert popen_contexts == ["thread"]
    done_msgs = [m for m in ws.sent if isinstance(m, str) and "playback_done" in m]
    assert done_msgs, ws.sent
    assert '"seq":7' in done_msgs[0]
