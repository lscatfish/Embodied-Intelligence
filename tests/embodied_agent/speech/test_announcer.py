"""Announcer（播报唯一入口，issue #340）单元测试。

四性质直接对应需求：FIFO 串行零重叠、打断清队列+掐在途、语音离线不阻塞、
wait_idle 收口语义。测试缝：fake 底层语音客户端（只留痕+可控完成事件）。
"""

from __future__ import annotations

import asyncio

import pytest

from embodied_agent.speech.announcer import Announcer


class FakeSpeechClient:
    """可控节奏的语音客户端 fake：记录调用序，播报完成由测试显式放行。"""

    def __init__(self, *, auto_finish: bool = True) -> None:
        self.calls: list[tuple[str, str]] = []  # ("speak"|"file", payload) 严格时序
        self.cancel_count = 0
        self._auto_finish = auto_finish
        self._finish_gate = asyncio.Event()
        if auto_finish:
            self._finish_gate.set()

    async def speak(self, text: str) -> None:
        self.calls.append(("speak", text))

    async def speak_file(self, wav_path: str) -> None:
        self.calls.append(("file", wav_path))

    async def wait_for_tts_done(self, timeout: float = 30.0) -> bool:
        await self._finish_gate.wait()
        return True

    async def cancel_speak(self) -> None:
        self.cancel_count += 1
        self._finish_gate.set()  # 掐断在途：等播完的协程立即放行

    def hold_playback(self) -> None:
        """进入"播报中"状态：wait_for_tts_done 阻塞直到 release/cancel。"""
        self._finish_gate.clear()

    def release_playback(self) -> None:
        self._finish_gate.set()


@pytest.mark.asyncio
async def test_fifo_serialized_no_overlap():
    """多条 announce 严格按序发出：前一条播完才发下一条，零重叠。"""
    client = FakeSpeechClient(auto_finish=False)
    client.hold_playback()
    announcer = Announcer(client)

    announcer.announce("第一条")
    announcer.announce("第二条")
    announcer.announce_file("/a.wav")

    # 在途第一条未播完：后两条不得发出（单槽不变量）
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert client.calls == [("speak", "第一条")]

    client.release_playback()
    await announcer.wait_idle()
    assert client.calls == [("speak", "第一条"), ("speak", "第二条"), ("file", "/a.wav")]
    await announcer.close()


@pytest.mark.asyncio
async def test_cancel_clears_queue_and_interrupts_inflight():
    """cancel：未播队列全部丢弃 + 掐断在途；之后可立即恢复播报。"""
    client = FakeSpeechClient(auto_finish=False)
    client.hold_playback()
    announcer = Announcer(client)

    announcer.announce("在途")
    announcer.announce("未播一")
    announcer.announce("未播二")
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    await announcer.cancel()
    await announcer.wait_idle()
    assert client.cancel_count == 1
    assert client.calls == [("speak", "在途")]  # 未播两条被丢弃

    # 打断后立即可用（stopped.wav 场景）
    announcer.announce("打断后")
    client.release_playback()
    await announcer.wait_idle()
    assert client.calls == [("speak", "在途"), ("speak", "打断后")]
    await announcer.close()


@pytest.mark.asyncio
async def test_offline_client_does_not_block_or_accumulate():
    """语音离线（speak 立即返回、wait 立即完成）：入队即返、队列排空、不抛异常。"""
    client = FakeSpeechClient(auto_finish=True)
    announcer = Announcer(client)

    for i in range(5):
        announcer.announce(f"第{i}条")
    await asyncio.wait_for(announcer.wait_idle(), timeout=1.0)
    assert len(client.calls) == 5
    await announcer.close()


@pytest.mark.asyncio
async def test_announce_failure_does_not_jam_queue():
    """单条播报抛异常：记日志后继续消费，队列不卡死。"""

    class FlakyClient(FakeSpeechClient):
        async def speak(self, text: str) -> None:
            if text == "炸":
                raise RuntimeError("模拟播报失败")
            await super().speak(text)

    client = FlakyClient()
    announcer = Announcer(client)
    announcer.announce("炸")
    announcer.announce("正常")
    await asyncio.wait_for(announcer.wait_idle(), timeout=1.0)
    assert client.calls == [("speak", "正常")]
    await announcer.close()


@pytest.mark.asyncio
async def test_announce_and_wait_blocks_until_played():
    """announce_and_wait / announce_file_and_wait：播完才返回（收口场景）。"""
    client = FakeSpeechClient(auto_finish=False)
    client.hold_playback()
    announcer = Announcer(client)

    done = asyncio.create_task(announcer.announce_and_wait("收口"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not done.done()  # 未播完不返回
    client.release_playback()
    await asyncio.wait_for(done, timeout=1.0)
    assert client.calls == [("speak", "收口")]

    await announcer.announce_file_and_wait("/a.wav")
    assert client.calls[-1] == ("file", "/a.wav")
    await announcer.close()


@pytest.mark.asyncio
async def test_cancel_race_recovers_inflight_speak():
    """cancel 竞态（issue #340 评审修复）：speak 在 cancel 途中落地时补掐一刀。

    worker 已出队、speak HTTP 在途时 cancel 到达：首次 cancel_speak 掐不到这条
    尚未落地的播报，Announcer 按代际变化补发第二次 cancel_speak，保证在途必断。
    """
    client = FakeSpeechClient(auto_finish=False)
    speak_landed = asyncio.Event()
    speak_gate = asyncio.Event()

    async def slow_speak(text: str) -> None:
        client.calls.append(("speak", text))
        speak_landed.set()
        await speak_gate.wait()  # 模拟 HTTP 在途

    client.speak = slow_speak  # type: ignore[method-assign]
    client.hold_playback()
    announcer = Announcer(client)

    announcer.announce("在途中")
    await asyncio.wait_for(speak_landed.wait(), timeout=1.0)
    await announcer.cancel()  # 首次 cancel：speak 尚未返回
    assert client.cancel_count == 1

    speak_gate.set()  # speak 随后才落地
    await announcer.wait_idle()
    assert client.cancel_count == 2  # 代际变化 → 补掐
    await announcer.close()


@pytest.mark.asyncio
async def test_wait_idle_returns_immediately_when_idle():
    """空队列时 wait_idle 立即返回；在途期间不返回。"""
    client = FakeSpeechClient(auto_finish=False)
    announcer = Announcer(client)
    await asyncio.wait_for(announcer.wait_idle(), timeout=0.1)

    client.hold_playback()
    announcer.announce("在途")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(announcer.wait_idle(), timeout=0.05)
    client.release_playback()
    await asyncio.wait_for(announcer.wait_idle(), timeout=1.0)
    await announcer.close()
