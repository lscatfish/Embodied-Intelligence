# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX audio bridge: forwards mic audio to PC and plays PC audio via aplay."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import subprocess
import tempfile
import wave
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from threading import Timer

import numpy as np
from audio_io import CaptureAudioIO
from config import SpeechConfig
from loguru import logger
from protocol import BridgeHello, PlaybackControl

try:
    from websockets.asyncio.client import connect
except Exception:  # pragma: no cover - compatibility fallback
    from websockets.legacy.client import connect  # type: ignore[assignment]


class _WsLogPushSink:
    """loguru sink：把日志行通过 WS 推到 PC 的日志 ingest 端口。

    线程安全 queue + sender task；断线指数退避重连（1s 起步、翻倍、10s 封顶）；
    队列满丢弃（不阻塞音频主循环）。sender 任务持引用、可停止、队列空时事件等待
    （issue #420/#800：取代旧版 0.1s 忙轮询）。与 src/embodied_agent/speech/eai_bridge.py
    及 speech_dist/log_push.py 的 sink 同源对齐，仅 source 字段不同（"eai_box" vs "speech"）。
    """

    def __init__(self, host: str, port: int) -> None:
        self._uri = f"ws://{host}:{port}/"
        self._queue: queue.Queue = queue.Queue(maxsize=1000)
        self._new_entry = asyncio.Event()  # 队列非空信号：取代 0.1s 忙轮询
        self._stop_event = asyncio.Event()
        self._sender_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._sender_task = asyncio.create_task(self._sender())

    @property
    def started(self) -> bool:
        """sender 任务是否已启动（start 后为 True，stop 后为 False）。"""
        return self._sender_task is not None

    @property
    def queue_size(self) -> int:
        """日志队列当前积压条数（只读观测）。"""
        return self._queue.qsize()

    async def stop(self) -> None:
        """停止推送循环并等待 sender 退出（进程关停时调用）。"""
        self._stop_event.set()
        self._new_entry.set()  # 唤醒可能在等队列的 sender
        if self._sender_task is not None:
            self._sender_task.cancel()
            try:
                await self._sender_task
            except asyncio.CancelledError:
                pass
            self._sender_task = None

    async def next_entry(self):
        """取下一条日志；队列为空时挂起等新条目或停止信号。"""
        while True:
            try:
                return self._queue.get_nowait()
            except queue.Empty:
                self._new_entry.clear()
                try:
                    # 复查：兜住 Empty 与 clear 之间入队、set 被本次 clear 擦掉的条目（issue #831）
                    return self._queue.get_nowait()
                except queue.Empty:
                    wait_new = asyncio.create_task(self._new_entry.wait())
                    wait_stop = asyncio.create_task(self._stop_event.wait())
                    done, pending = await asyncio.wait({wait_new, wait_stop}, return_when=asyncio.FIRST_COMPLETED)
                    for task in pending:
                        task.cancel()
                    if wait_stop in done:
                        return None

    async def _sender(self) -> None:
        # Backoff 节拍（1.0 起步、翻倍、10.0 封顶）内联展开，与
        # src speech/backoff.py::Backoff 默认值对齐（铺平包无法 import src，issue #420）
        backoff = 1.0
        while not self._stop_event.is_set():
            try:
                async with connect(self._uri) as ws:
                    backoff = 1.0
                    while not self._stop_event.is_set():
                        entry = await self.next_entry()
                        if entry is None:
                            break
                        await ws.send(json.dumps(entry, ensure_ascii=False))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 断线重连，不抛
                pass
            # 退避等待可被停止信号打断
            wait_backoff = asyncio.create_task(asyncio.sleep(backoff))
            wait_stop = asyncio.create_task(self._stop_event.wait())
            _, pending = await asyncio.wait({wait_backoff, wait_stop}, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            backoff = min(backoff * 2, 10.0)

    def __call__(self, message) -> None:
        record = message.record
        level = record["level"].name.lower()
        if level == "critical":
            level = "error"
        entry = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "level": level,
            "message": str(record["message"]),
            "source": "eai_box",
        }
        try:
            self._queue.put_nowait(entry)
            self._new_entry.set()  # 唤醒等待中的 sender
        except queue.Full:
            pass  # 队列满丢弃，不阻塞音频主循环


class AplayPlayer:
    """Play PCM audio on EAI_BOX using ALSA aplay with WAV files."""

    def __init__(self) -> None:
        self._buffer: bytearray | None = None
        self._sample_rate: int = 16000
        self._channels: int = 1
        self._sample_width: int = 2
        self._process: subprocess.Popen | None = None

    @property
    def buffer_len(self) -> int:
        """当前播放段已缓冲的 PCM 字节数（只读观测；无缓冲段时为 0）。"""
        return 0 if self._buffer is None else len(self._buffer)

    def start(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        sample_width: int = 2,
    ) -> None:
        self.cancel()
        self._sample_rate = sample_rate
        self._channels = channels
        self._sample_width = sample_width
        self._buffer = bytearray()

    def feed(self, pcm_bytes: bytes) -> None:
        if self._buffer is not None:
            self._buffer.extend(pcm_bytes)

    def _write_wav(self, path: Path) -> None:
        if self._buffer is None:
            return
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(self._channels)
            wf.setsampwidth(self._sample_width)
            wf.setframerate(self._sample_rate)
            wf.writeframes(self._buffer)

    def finish(self) -> subprocess.Popen | None:
        """结束一段音频，写 WAV 并启动 aplay 播放。返回播放进程（无内容时 None）。"""
        if self._buffer is None or len(self._buffer) == 0:
            self._buffer = None
            return None
        fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="eai_box_tts_")
        try:
            os.close(fd)
        except Exception:
            pass
        wav_path = Path(tmp_path)
        try:
            self._write_wav(wav_path)
            logger.info(f"Playing WAV via aplay: {wav_path} ({len(self._buffer)} bytes)")
            self._process = subprocess.Popen(
                ["aplay", "-D", "default", str(wav_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            # 捕获本段进程引用做清理（self._process 可能很快被下一段覆盖）
            Timer(0.5, self._cleanup_wav, args=[wav_path, self._process]).start()
            return self._process
        except Exception:
            logger.exception("aplay playback failed")
            wav_path.unlink(missing_ok=True)
            return None
        finally:
            self._buffer = None

    def _cleanup_wav(self, wav_path: Path, proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                Timer(0.5, self._cleanup_wav, args=[wav_path, proc]).start()
                return
            wav_path.unlink(missing_ok=True)
        except Exception:
            pass

    def cancel(self) -> None:
        self._buffer = None
        if self._process is not None and self._process.poll() is None:
            proc = self._process
            try:
                proc.terminate()
                # 不阻塞等待（事件循环不能停）；0.5s 后若未退出由 Timer 强杀
                Timer(0.5, self._force_kill, args=[proc]).start()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            finally:
                self._process = None

    @staticmethod
    def _force_kill(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass


class EaiAudioBridge:
    """Minimal audio gateway that runs on the EAI_BOX."""

    def __init__(self, config: SpeechConfig) -> None:
        self.config = config
        self.audio = CaptureAudioIO(
            sample_rate=config.sample_rate,
            blocksize=config.bridge_chunk_samples,
            channels=config.channels,
            dtype="int16",
        )
        self.player = AplayPlayer()
        self._playing = False
        self._pcm_received = 0  # 当前播放段已累计接收的 PCM 字节数（卡死取证）
        self._pcm_last_logged = 0  # 上次记录进度时的字节数（每 64KB 记一次，防分片刷日志）

    @property
    def playing(self) -> bool:
        """当前是否处于播放段接收状态（只读观测；playback_start→True，end/cancel→False）。"""
        return self._playing

    async def _capture_stream(self) -> AsyncIterator[bytes]:
        async for chunk in self.audio.capture_iter():
            yield chunk.astype(np.int16).tobytes()

    async def run(self) -> None:
        uri = f"ws://{self.config.bridge_target_host}:{self.config.pc_http_port}/v1/audio"
        logger.info(f"EAI_BOX bridge connecting to {uri}")
        # 日志推送到 PC ingest 端口（供前端日志查看器）
        log_sink = _WsLogPushSink(self.config.bridge_target_host, self.config.log_ingest_port)
        await log_sink.start()
        logger.add(log_sink, level="DEBUG")
        self.audio.start()
        try:
            async with connect(uri) as ws:
                await ws.send(BridgeHello().model_dump_json())
                logger.info("Sent hello to PC speech service")
                send_task = asyncio.create_task(self._send_mic(ws))
                recv_task = asyncio.create_task(self._recv_control(ws))
                heartbeat_task = asyncio.create_task(self._heartbeat())
                try:
                    await asyncio.gather(send_task, recv_task)
                finally:
                    heartbeat_task.cancel()
        finally:
            self.audio.stop()
            self.player.cancel()

    async def _heartbeat(self) -> None:
        """事件循环心跳（5s）：卡死取证——心跳停 = loop 冻结；心跳正常 = 链路慢。"""
        while True:
            await asyncio.sleep(5)
            logger.debug("hb alive")

    async def _send_mic(self, ws) -> None:
        async for pcm_bytes in self._capture_stream():
            await ws.send(pcm_bytes)

    async def _recv_control(self, ws) -> None:
        current_seq: int | None = None
        async for message in ws:
            if isinstance(message, bytes):
                if self._playing:
                    self.player.feed(message)
                    self._pcm_received += len(message)
                    if self._pcm_received - self._pcm_last_logged >= 65536:
                        self._pcm_last_logged = self._pcm_received
                        logger.info(f"playback pcm received: {self._pcm_received}B total")
                continue
            try:
                ctrl = PlaybackControl.model_validate_json(message)
            except Exception:
                logger.warning(f"Unknown control message: {message!r}")
                continue
            if ctrl.type == "playback_start":
                self._playing = True
                current_seq = ctrl.seq
                self._pcm_received = 0
                self._pcm_last_logged = 0
                self.player.start(
                    sample_rate=ctrl.sample_rate or 16000,
                    channels=ctrl.channels or 1,
                    sample_width=ctrl.sample_width or 2,
                )
                logger.info("Playback started")
            elif ctrl.type == "playback_end":
                self._playing = False
                # 写 WAV + Popen 启动移出事件循环（issue #1056）：finish 保持同步签名，返回 Popen 语义不变
                proc = await asyncio.to_thread(self.player.finish)
                logger.info(f"Playback ended (received {self._pcm_received}B)")
                if proc is not None:
                    asyncio.create_task(self._notify_playback_done(ws, proc, current_seq))
            elif ctrl.type == "cancel_playback":
                self._playing = False
                self.player.cancel()
                logger.info("Playback cancelled")
            elif ctrl.type == "ping":
                await ws.send(PlaybackControl(type="pong").model_dump_json())

    async def _notify_playback_done(self, ws, proc: subprocess.Popen, seq: int | None) -> None:
        """监视 aplay 进程，退出后向 PC 回发 playback_done（带 seq 回显，含被打断的情况）。"""
        while proc.poll() is None:
            await asyncio.sleep(0.1)
        try:
            await ws.send(PlaybackControl(type="playback_done", seq=seq).model_dump_json(exclude_none=True))
            logger.info(f"Playback done notified (seq={seq})")
        except Exception:  # noqa: BLE001 - 连接断开时丢弃回执
            pass


def run_eai_bridge() -> None:
    config = SpeechConfig()
    bridge = EaiAudioBridge(config)
    try:
        asyncio.run(bridge.run())
    except KeyboardInterrupt:
        logger.info("EAI_BOX bridge stopped")
    except Exception:
        # 未捕获异常的 traceback 灌进 loguru -> 推送队列（前端可见）+ 默认 stderr sink（journal 兜底）；
        # re-raise 保持非零退出码，systemd Restart=always 仍会重启
        logger.exception("EAI_BOX bridge crashed")
        raise


if __name__ == "__main__":
    run_eai_bridge()
