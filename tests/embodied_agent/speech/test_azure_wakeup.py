"""Azure keyword wake word tests."""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch

import numpy as np

from embodied_agent.speech.engines import azure_wakeup
from embodied_agent.speech.engines.azure_wakeup import AzureKeywordWakeWord


def _mock_speechsdk():
    mock = MagicMock()
    mock.ResultReason.RecognizedKeyword = "RecognizedKeyword"
    return mock


def _patch_all(mock_speechsdk):
    return patch.multiple(
        "embodied_agent.speech.engines.azure_wakeup",
        speechsdk=mock_speechsdk,
        # 用 MagicMock 实例：__init__ 里 PushAudioInputStream() 返回 instance.return_value（即受控 stream）
        PushAudioInputStream=MagicMock(),
        AudioConfig=MagicMock,
    )


def _trigger_recognized_keyword() -> None:
    """经 fake SDK 注册的 recognized 回调触发命中路径（不触碰 _detected_event 私有）。"""
    recognizer = azure_wakeup.speechsdk.KeywordRecognizer.return_value
    recognized_cb = recognizer.recognized.connect.call_args[0][0]
    evt = MagicMock()
    evt.result.reason = "RecognizedKeyword"
    recognized_cb(evt)


def _stream() -> MagicMock:
    """fake SDK 的 PushAudioInputStream 实例（构造时创建，经模块 patch 公开可达）。"""
    return azure_wakeup.PushAudioInputStream.return_value


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_process_frame_detects_keyword(_mock_exists: MagicMock) -> None:
    wake = AzureKeywordWakeWord("dummy.table")
    _trigger_recognized_keyword()
    pcm = np.zeros(1600, dtype=np.int16)
    idx = wake.process(pcm)
    assert idx == 0
    # detection flag is cleared after being reported
    assert wake.process(pcm) == -1
    wake.close()


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_process_frame_no_detection(_mock_exists: MagicMock) -> None:
    wake = AzureKeywordWakeWord("dummy.table")
    pcm = np.zeros(1600, dtype=np.int16)
    idx = wake.process(pcm)
    assert idx == -1
    wake.close()


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_process_never_blocks_when_stream_write_blocked(_mock_exists: MagicMock) -> None:
    """stream.write 阻塞（SDK 会话结束，实测 87~116s）时 process() 仍毫秒返回：
    PCM 走有界队列，write 阻塞只堵专职 feeder 线程。"""
    wake = AzureKeywordWakeWord("dummy.table")
    block = threading.Event()  # 永不置位 → write 永远阻塞
    _stream().write.side_effect = lambda data: block.wait()

    pcm = np.zeros(1600, dtype=np.int16)
    t0 = time.monotonic()
    for _ in range(50):  # 超出队列上限（20）也要走丢最旧，不得阻塞
        assert wake.process(pcm) == -1
    cost = time.monotonic() - t0
    assert cost < 1.0

    # 喂流线程确实堵在 write 上（而不是悄悄丢了所有块）
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and wake.queue_size == 0:
        time.sleep(0.05)
    assert wake.queue_size > 0

    # 命中检测路径在 write 阻塞期间照常工作
    _trigger_recognized_keyword()
    assert wake.process(pcm) == 0

    wake.close()


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_feeder_delivers_queued_pcm(_mock_exists: MagicMock) -> None:
    """正常路径：feeder 线程把队列里的 PCM 写入 stream。"""
    wake = AzureKeywordWakeWord("dummy.table")
    pcm = np.arange(1600, dtype=np.int16)
    wake.process(pcm)

    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not _stream().write.called:
        time.sleep(0.02)
    _stream().write.assert_called_once_with(pcm.tobytes())
    wake.close()
