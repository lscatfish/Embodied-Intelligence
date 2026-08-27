# SPDX-License-Identifier: Apache-2.0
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
def test_process_never_blocks_when_stream_write_blocked(_mock_exists: MagicMock, wait_until_sync) -> None:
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
    wait_until_sync(lambda: wake.queue_size > 0)
    assert wake.queue_size > 0

    # 命中检测路径在 write 阻塞期间照常工作
    _trigger_recognized_keyword()
    assert wake.process(pcm) == 0

    wake.close()


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_feeder_delivers_queued_pcm(_mock_exists: MagicMock, wait_until_sync) -> None:
    """正常路径：feeder 线程把队列里的 PCM 写入 stream。"""
    wake = AzureKeywordWakeWord("dummy.table")
    pcm = np.arange(1600, dtype=np.int16)
    wake.process(pcm)

    wait_until_sync(lambda: _stream().write.called)
    _stream().write.assert_called_once_with(pcm.tobytes())
    wake.close()


@_patch_all(_mock_speechsdk())
@patch("embodied_agent.speech.engines.azure_wakeup.Path.exists", return_value=True)
def test_close_returns_promptly_when_feeder_blocks_holding_lock(_mock_exists: MagicMock) -> None:
    """feeder 正阻塞持锁（SDK 会话结束实测 87~116s）时 close() 限时返回不挂起。

    评审 M2：close() 的 acquire(timeout=0.5) 放弃锁路径须确定性锁定——持锁时
    close 在超时窗口内返回、锁外完成 stop/close、feeder 见 stream 已清不再写流。
    """
    wake = AzureKeywordWakeWord("dummy.table")
    block = threading.Event()  # 置位前 write 永久阻塞（feeder 持锁）
    entered_write = threading.Event()  # 标记 feeder 已持锁进入 stream.write
    stream = _stream()
    stream.write.side_effect = lambda data: (entered_write.set(), block.wait())[1]

    wake.process(np.zeros(1600, dtype=np.int16))
    # 确定性：等待 feeder 确实持锁阻塞在 write 上（消除 close/持锁竞态）
    assert entered_write.wait(timeout=2.0)

    t0 = time.monotonic()
    wake.close()
    assert time.monotonic() - t0 < 2.0  # acquire(timeout=0.5) 放弃锁，不挂起

    # 锁外完成收尾：关流 + 停识别器
    stream.close.assert_called_once()
    azure_wakeup.speechsdk.KeywordRecognizer.return_value.stop_recognition_async.assert_called_once()

    # 释放 write 阻塞：feeder 拿到锁后再进循环看到 stream 已清（None）即退出，不再写流
    writes_before = stream.write.call_count
    block.set()
    # 固定窗口负断言：给 feeder 1s 窗口尝试错误写流，计数不变才通过。wait_until_sync
    # 只等正条件（条件达成即返），「N 秒内不得发生」的负窗口语义无法表达，保留手搓轮询
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and stream.write.call_count == writes_before:
        time.sleep(0.05)
    assert stream.write.call_count == writes_before  # 不再往已关闭的流写
