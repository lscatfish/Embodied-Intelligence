# SPDX-License-Identifier: Apache-2.0
"""Agent 层语音播报唯一入口（issue #340）。

全部业务播报经 Announcer 串行发出：内部 FIFO 队列 + 消费协程，逐条 speak 并等
tts.finished 播完再发下一条——播报之间零重叠、零重复；announce 入队即返，
运动与播报并行不互等。cancel() 清空未播队列并掐断在途播报（停止/复位/唤醒
打断语义）。SpeechClient 的 request_id 单槽不变量由此从"全代码库调用纪律"
收敛为本模块内部机制：业务代码不再直接调 speak，撞车在结构上不可能发生。
"""

from __future__ import annotations

import asyncio
import logging

_log = logging.getLogger(__name__)


class Announcer:
    """播报串行器：agent 层唯一播报入口。

    线程模型：与业务共享同一事件循环；消费协程惰性创建（首条 announce 时），
    close() 由组合根在关闭时调用。语音离线时经客户端失败兜底（speak 立即置位
    完成事件）快速排空队列，不阻塞、不堆积、不抛异常。
    """

    def __init__(self, client) -> None:
        self._client = client  # SpeechClient 或测试 fake（speak/speak_file/wait_for_tts_done/cancel_speak）
        self._queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self._worker: asyncio.Task | None = None
        self._epoch = 0  # cancel 代际：worker 据此识别"speak 在 cancel 途中落地"并补掐（竞态收口）

    # ─── 播报（全部 fire-and-forget） ───

    def announce(self, text: str) -> None:
        """播报文本：入队即返，运动不等播报。"""
        self._enqueue(("speak", text))

    def announce_file(self, wav_path: str) -> None:
        """播放预合成 WAV：入队即返。"""
        self._enqueue(("file", wav_path))

    async def announce_and_wait(self, text: str) -> None:
        """播报文本并等播完（收口场景：无后续工作可并行的播报点）。"""
        self.announce(text)
        await self.wait_idle()

    async def announce_file_and_wait(self, wav_path: str) -> None:
        """播放预合成 WAV 并等播完（收口场景）。"""
        self.announce_file(wav_path)
        await self.wait_idle()

    # ─── 收口与打断 ───

    async def wait_idle(self) -> None:
        """等队列播完（含等候期间新入队的条目）。"""
        await self._queue.join()

    async def cancel(self) -> None:
        """打断：丢弃全部未播条目 + 掐断在途播报。之后可立即 announce 新条目。"""
        self._epoch += 1
        while True:
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._queue.task_done()
        await self._client.cancel_speak()

    async def close(self) -> None:
        """停消费协程（组合根关闭时调用）；未播条目随服务退出丢弃。"""
        if self._worker is not None:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    # ─── 内部 ───

    def _enqueue(self, item: tuple[str, str]) -> None:
        self._queue.put_nowait(item)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        """消费协程：逐条发出并等播完（单槽不变量的唯一执行点）。"""
        while True:
            kind, payload = await self._queue.get()
            epoch = self._epoch
            try:
                if kind == "speak":
                    await self._client.speak(payload)
                else:
                    await self._client.speak_file(payload)
                if self._epoch != epoch:
                    # cancel 竞态收口：本条 speak 的 HTTP 在 cancel 之后才落到服务端，
                    # 首次 cancel_speak 掐不到它 → 按代际变化补掐一刀，保证"在途必断"
                    await self._client.cancel_speak()
                await self._client.wait_for_tts_done()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单条播报失败不中断队列消费
                _log.exception("播报失败，继续队列下一条")
            finally:
                self._queue.task_done()


__all__ = ["Announcer"]
