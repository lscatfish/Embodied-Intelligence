# SPDX-License-Identifier: Apache-2.0
"""bridge_dist 内联 _WsLogPushSink 盒端测试：去忙轮询 + stop 生命周期（issue #800）。

与 speech_dist/log_push.py 的盒端测试（tests/embodied_agent/speech/test_box_log_push.py）对称，
锁 #800 修复后三处 sink 对齐的新语义：next_entry 空队列挂起等待（取代 0.1s 忙轮询）、
sender 任务持引用可停止、stop 后资源释放（started 复位、幂等）。

加载隔离：bridge_dist 与 speech_dist 共享裸模块名（config/audio_io/protocol），
直接 sys.path.insert + import 会把裸名注册进全局 sys.modules，与同 worker 的
speech_dist 测试（test_box_speech_pipeline 等）冲突。故用 importlib 按文件路径加载
bridge_dist 模块，并在 finally 中恢复 sys.modules/sys.path，杜绝跨测试污染。

私有面豁免登记（tests/AGENTS.md 核心纪律 2）：deploy/linux/bridge_dist 是盒端独立
部署脚本（非 src/ 包），`_WsLogPushSink` 是其日志推送 sink 的唯一实现，无公开工厂/
出口可走；本文件锁的是 #800 挂起语义等行为而非装配接线，经私有类进入属唯一可测
入口，故豁免「断言只走公开接口」；脚本内类改名时本文件随改（红为预期信号）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_BRIDGE_DIST = Path(__file__).resolve().parents[3] / "deploy" / "linux" / "bridge_dist"

# 队列容量是生产常量（queue.Queue(maxsize=1000)），此处固定值锁定"满则丢"行为
_QUEUE_CAPACITY = 1000


def _load_bridge_eai_bridge():
    """隔离加载 bridge_dist/eai_bridge.py（含其本地依赖），加载后还原全局模块表与路径。"""
    _names = ("config", "audio_io", "protocol", "eai_bridge")
    prev_path = list(sys.path)
    prev_modules = {name: sys.modules.get(name) for name in _names}
    try:
        sys.path.insert(0, str(_BRIDGE_DIST))
        modules: dict[str, object] = {}
        for name in _names:
            spec = importlib.util.spec_from_file_location(name, _BRIDGE_DIST / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            modules[name] = module
        for name in _names:
            modules[name].__spec__.loader.exec_module(modules[name])
        return modules["eai_bridge"]
    finally:
        for name, prev in prev_modules.items():
            if prev is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = prev
        sys.path[:] = prev_path


eai_bridge = _load_bridge_eai_bridge()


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


def _make_sink():
    return eai_bridge._WsLogPushSink("1.2.3.4", 8081)


class TestBridgeDistLogSink:
    def test_enqueue_is_never_blocking_when_full(self):
        """队列满时丢弃新日志，sink 调用永不抛异常（不阻塞音频主循环）。"""
        sink = _make_sink()
        for _ in range(_QUEUE_CAPACITY + 10):
            sink(_fake_record())
        assert sink.queue_size == _QUEUE_CAPACITY
        sink(_fake_record())  # 满队列再写入也不抛
        assert sink.queue_size == _QUEUE_CAPACITY

    @pytest.mark.asyncio
    async def test_next_entry_suspends_on_empty_queue(self):
        """空队列时 next_entry 挂起等待（取代 0.1s 忙轮询）：短超时内不应返回。"""
        sink = _make_sink()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(sink.next_entry(), timeout=0.05)

    @pytest.mark.asyncio
    async def test_next_entry_wakes_on_new_entry(self):
        """空队列挂起中的 next_entry 被新日志唤醒并返回该条目。"""
        sink = _make_sink()
        pending = asyncio.create_task(sink.next_entry())
        # 确保已挂起等待：挂起状态无可观察探针，固定窗口为「空队列先挂起再被唤醒」的语义前提
        await asyncio.sleep(0.05)
        sink(_fake_record("桥接日志"))
        entry = await asyncio.wait_for(pending, timeout=1.0)
        assert entry["message"] == "桥接日志"
        assert entry["source"] == "eai_box"

    @pytest.mark.asyncio
    async def test_next_entry_quenches_stale_signal(self):
        """陈旧 set 信号被淬灭后仍挂起等待（issue #831）。

        条目消费后事件保持 set（陈旧）；无 clear 淬灭时该陈旧 set 会让
        next_entry 虚返并立即再查空队列，退化成忙轮询。空队列下必须继续挂起。
        """
        sink = _make_sink()
        sink(_fake_record("先行日志"))
        assert (await sink.next_entry())["message"] == "先行日志"  # 消费后事件为陈旧 set
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(sink.next_entry(), timeout=0.05)

    @pytest.mark.asyncio
    async def test_next_entry_returns_none_after_stop(self):
        """stop 后 next_entry 立即返回 None（停止信号打断挂起等待；未 start 也允许 stop）。"""
        sink = _make_sink()
        await sink.stop()
        assert await sink.next_entry() is None

    @pytest.mark.asyncio
    @patch.object(eai_bridge, "connect")
    async def test_stop_releases_sender_task(self, fake_connect):
        """start 后 started=True；stop 打断空队列挂起中的 sender 并释放（started 复位、幂等）。"""
        fake_connect.return_value = FakeWs()
        sink = _make_sink()
        assert sink.started is False
        await sink.start()
        assert sink.started is True
        # 让 sender 进入空队列挂起：挂起状态无可观察探针，固定窗口为 stop 打断挂起的语义前提
        await asyncio.sleep(0.05)
        await sink.stop()
        assert sink.started is False
        await sink.stop()  # 幂等
        assert sink.started is False

    @pytest.mark.asyncio
    @patch.object(eai_bridge, "connect")
    async def test_sender_pushes_json_with_source_eai_box(self, fake_connect, wait_until):
        """sender 把队列条目经 WS 推 PC，条目带 source=eai_box。"""
        ws = FakeWs()
        fake_connect.return_value = ws

        sink = _make_sink()
        sink(_fake_record("桥接日志"))

        await sink.start()
        try:
            await wait_until(lambda: ws.sent)
        finally:
            await sink.stop()

        assert len(ws.sent) == 1
        entry = json.loads(ws.sent[0])
        assert entry["source"] == "eai_box"
        assert entry["message"] == "桥接日志"
        assert entry["level"] == "info"
