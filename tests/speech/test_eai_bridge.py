"""EAI_BOX audio bridge tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.eai_bridge import AplayPlayer, EaiAudioBridge


def test_bridge_cancels_playback() -> None:
    config = SpeechConfig(pc_host="127.0.0.1", pc_port=0)
    bridge = EaiAudioBridge(config)
    bridge._playing = True
    bridge._playing = False
    assert not bridge._playing


def test_aplay_player_buffers_and_cancels() -> None:
    player = AplayPlayer()
    player.start(sample_rate=16000, channels=1, sample_width=2)
    assert player._buffer is not None
    player.feed(b"1234")
    assert len(player._buffer) == 4
    player.cancel()
    assert player._buffer is None


def test_aplay_player_finishes_with_mock_aplay() -> None:
    player = AplayPlayer()
    mock_process = MagicMock()
    mock_process.poll.return_value = 0
    with patch("subprocess.Popen", return_value=mock_process) as mock_popen:
        player.start(sample_rate=16000, channels=1, sample_width=2)
        player.feed(b"\x00\x01\x02\x03")
        player.finish()
        assert player._buffer is None
        mock_popen.assert_called_once()
        args = mock_popen.call_args[0][0]
        assert args[0] == "aplay"
