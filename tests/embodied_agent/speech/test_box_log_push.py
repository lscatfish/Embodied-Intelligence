# SPDX-License-Identifier: Apache-2.0
"""盒子端日志推送组件测试：队列 + 独立 sender，断线不阻塞主循环。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_SPEECH_DIST = Path(__file__).resolve().parents[3] / "deploy" / "linux" / "speech_dist"
if str(_SPEECH_DIST) not in sys.path:
    sys.path.insert(0, str(_SPEECH_DIST))

import log_push  # noqa: E402

# 队列容量是生产常量（queue.Queue(maxsize=1000)），此处固定值锁定"满则丢"行为
_QUEUE_CAPACITY = 1000


class FakeWs:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, data: str) -> None:
        self.sent.append(data)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def _fake_record(text: str = "hello") -> SimpleNamespace:
    return SimpleNamespace(record={"level": SimpleNamespace(name="INFO"), "message": text})


class TestLogPush:
    def test_enqueue_is_never_blocking_when_full(self):
        """队列满时丢弃新日志，sink 调用永不抛异常（不阻塞主循环）。"""
        sink = log_push.WsLogPushSink("1.2.3.4", 8081)
        for _ in range(_QUEUE_CAPACITY + 10):
            sink(_fake_record())
        assert sink.queue_size == _QUEUE_CAPACITY
        sink(_fake_record())  # 满队列再写入也不抛
        assert sink.queue_size == _QUEUE_CAPACITY

    @pytest.mark.asyncio
    async def test_next_entry_quenches_stale_signal(self):
        """陈旧 set 信号被淬灭后仍挂起等待（issue #831）。

        条目消费后事件保持 set（陈旧）；无 clear 淬灭时该陈旧 set 会让
        next_entry 虚返并立即再查空队列，退化成忙轮询。空队列下必须继续挂起。
        """
        sink = log_push.WsLogPushSink("1.2.3.4", 8081)
        sink(_fake_record("先行日志"))
        assert (await sink.next_entry())["message"] == "先行日志"  # 消费后事件为陈旧 set
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(sink.next_entry(), timeout=0.05)

    @pytest.mark.asyncio
    @patch("log_push.connect")
    async def test_sender_pushes_json_with_source_speech(self, fake_connect):
        """sender 把队列条目经 WS 推 PC，条目带 source=speech。"""
        ws = FakeWs()
        fake_connect.return_value = ws

        sink = log_push.WsLogPushSink("1.2.3.4", 8081)
        sink(_fake_record("盒子端语音日志"))

        await sink.start()
        try:
            for _ in range(100):
                if ws.sent:
                    break
                await asyncio.sleep(0.01)
        finally:
            await sink.stop()

        assert len(ws.sent) == 1
        entry = json.loads(ws.sent[0])
        assert entry["source"] == "speech"
        assert entry["message"] == "盒子端语音日志"
        assert entry["level"] == "info"
