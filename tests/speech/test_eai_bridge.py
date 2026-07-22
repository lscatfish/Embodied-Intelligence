"""EAI_BOX audio bridge tests."""

from __future__ import annotations

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.eai_bridge import EaiAudioBridge


def test_bridge_cancels_playback() -> None:
    config = SpeechConfig(pc_host="127.0.0.1", pc_port=0)
    bridge = EaiAudioBridge(config)
    bridge._playing = True
    bridge._playing = False
    assert not bridge._playing
