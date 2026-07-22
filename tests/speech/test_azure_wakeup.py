"""Azure keyword wake word tests."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import numpy as np

from embodied_agent.speech.engines.azure_wakeup import AzureKeywordWakeWord


def _mock_speechsdk():
    mock = MagicMock()
    mock.ResultReason.RecognizedKeyword = "RecognizedKeyword"
    return mock


def _patch_all(mock_speechsdk):
    return patch.multiple(
        "embodied_agent.speech.engines.azure_wakeup",
        speechsdk=mock_speechsdk,
        PushAudioInputStream=MagicMock,
        AudioConfig=MagicMock,
    )


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_process_frame_detects_keyword(_mock_exists: MagicMock) -> None:
    wake = AzureKeywordWakeWord("dummy.table")
    wake._detected_event.set()
    pcm = np.zeros(1600, dtype=np.int16)
    idx = wake.process(pcm)
    assert idx == 0
    # detection flag is cleared after being reported
    assert wake.process(pcm) == -1


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_process_frame_no_detection(_mock_exists: MagicMock) -> None:
    wake = AzureKeywordWakeWord("dummy.table")
    pcm = np.zeros(1600, dtype=np.int16)
    idx = wake.process(pcm)
    assert idx == -1
