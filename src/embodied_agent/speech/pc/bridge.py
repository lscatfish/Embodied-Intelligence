# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX 音频桥接连接：WS 生命周期 + PCM 分片重发 + 播放 seq 追踪。

从 SpeechPipeline 提取的传输可靠性模块。
设计背景（59s/87s 发送黑洞事故）：Wi-Fi 链路丢包时 TCP 重传退避会让单个大帧
的 send 阻塞数十秒。对策：16KB 分片 + 5s 单次超时 + 整段 3 次重发 + 失败关连接。
"""

from __future__ import annotations

import asyncio
import time

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from loguru import logger

from embodied_agent.speech.protocol import PlaybackControl

PCM_CHUNK_BYTES = 16 * 1024
SEND_TIMEOUT_S = 5.0
SEND_MAX_ATTEMPTS = 3
SEND_RETRY_BACKOFF_S = 1.0


class BridgeConnection:
    """EAI_BOX 音频桥接连接管理。

    职责：WS 生命周期、PCM 分片发送（超时重试）、播放 seq 追踪与完成等待。
    SpeechPipeline 通过 send_playback() / cancel_playback() 调用，不关心传输细节。
    """

    def __init__(self) -> None:
        self._ws: WebSocket | None = None
        self._send_lock: asyncio.Lock = asyncio.Lock()
        self._playback_seq: int = 0
        self._playback_done_seq: int = 0
        self._playback_done_event: asyncio.Event = asyncio.Event()
        self.send_retry_backoff_s: float = SEND_RETRY_BACKOFF_S

    @property
    def ws(self) -> WebSocket | None:
        return self._ws

    @ws.setter
    def ws(self, value: WebSocket | None) -> None:
        self._ws = value

    @property
    def playback_seq(self) -> int:
        return self._playback_seq

    @property
    def playback_done_seq(self) -> int:
        return self._playback_done_seq

    @playback_done_seq.setter
    def playback_done_seq(self, value: int) -> None:
        self._playback_done_seq = value

    @property
    def playback_done_event(self) -> asyncio.Event:
        return self._playback_done_event

    def next_playback_seq(self) -> int:
        self._playback_seq += 1
        return self._playback_seq

    def on_playback_done(self, seq: int | None) -> None:
        """bridge 回发 playback_done：按 seq 记账，唤醒等待中的发送方。"""
        if seq is None:
            return
        logger.info(f"playback_done received (seq={seq})")
        if seq > self._playback_done_seq:
            self._playback_done_seq = seq
            self._playback_done_event.set()

    async def wait_playback_done(self, seq: int, timeout: float) -> bool:
        """等待指定 seq 的播放完成回执（超时返回 False）。"""
        deadline = time.monotonic() + timeout
        while self._playback_done_seq < seq:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._playback_done_event.clear()
            try:
                await asyncio.wait_for(self._playback_done_event.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                return False
        return True

    async def send_playback(self, pcm: np.ndarray, sr: int, seq: int) -> None:
        """发送 playback_start + PCM 分片 + playback_end（串行化、超时重试）。

        - PCM 按 16KB 分片：小突发对丢包不敏感，每片有进度日志可定位卡点；
        - 每次 send 带 5s 超时：不死等 TCP 退避；
        - 整段重发最多 3 次（box 收到重复 playback_start 会重置缓冲，天然幂等）；
        - 3 次都失败：主动关闭连接（触发 box 重连）并抛异常。
        """
        assert self._ws is not None
        data = pcm.tobytes()
        async with self._send_lock:
            for attempt in range(1, SEND_MAX_ATTEMPTS + 1):
                try:
                    await self._send_frames(data, sr, seq)
                    return
                except (asyncio.TimeoutError, WebSocketDisconnect, OSError, RuntimeError) as exc:
                    logger.warning(f"playback send attempt {attempt}/{SEND_MAX_ATTEMPTS} failed (seq={seq}): {exc}")
                    if attempt >= SEND_MAX_ATTEMPTS:
                        await self.close()
                        raise
                    await asyncio.sleep(self.send_retry_backoff_s)

    async def _send_frames(self, data: bytes, sr: int, seq: int) -> None:
        """完整发送一段播放帧（start + PCM 分片 + end）。任何一步超时/断线即抛异常。"""
        assert self._ws is not None
        _t0 = time.monotonic()
        await asyncio.wait_for(
            self._ws.send_text(
                PlaybackControl(
                    type="playback_start", sample_rate=sr, channels=1, sample_width=2, seq=seq
                ).model_dump_json(exclude_none=True)
            ),
            timeout=SEND_TIMEOUT_S,
        )
        total = len(data)
        sent = 0
        while sent < total:
            chunk = data[sent : sent + PCM_CHUNK_BYTES]
            await asyncio.wait_for(self._ws.send_bytes(chunk), timeout=SEND_TIMEOUT_S)
            sent += len(chunk)
            logger.info(f"playback pcm chunk sent: {sent}/{total}B (seq={seq})")
        await asyncio.wait_for(
            self._ws.send_text(PlaybackControl(type="playback_end").model_dump_json(exclude_none=True)),
            timeout=SEND_TIMEOUT_S,
        )
        _cost = time.monotonic() - _t0
        if _cost > 0.5:
            logger.warning(f"playback PCM send blocked {_cost:.2f}s (seq={seq}, 盒子接收阻塞/背压)")

    async def cancel_playback(self) -> None:
        """发送 cancel_playback 指令到 bridge（串行化，不与 PCM 发送并发）。"""
        if self._ws:
            async with self._send_lock:
                await self._ws.send_text(PlaybackControl(type="cancel_playback").model_dump_json(exclude_none=True))

    def mark_all_done(self) -> None:
        """标记当前所有播放为已完成（cancel 时解除等待）。"""
        self._playback_done_seq = self._playback_seq
        self._playback_done_event.set()

    async def close(self) -> None:
        """主动关闭 bridge 连接（发送连续失败后触发 box 重连）。"""
        ws = self._ws
        if ws is None:
            return
        try:
            await ws.close(code=1011)
        except Exception:  # noqa: BLE001
            pass
        if self._ws is ws:
            self._ws = None
