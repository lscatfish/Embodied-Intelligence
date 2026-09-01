# SPDX-License-Identifier: Apache-2.0
"""盒子端语音服务：唤醒/VAD/ASR/TTS 全在本地运行（CPU），音频采集/播放走本地设备。

与 src/embodied_agent/speech/pc_service.py 同源的铺平拷贝，差异仅在传输层：
- 音频输入：本地麦克风（CaptureAudioIO）直接喂管线，不再经 WS 桥接；
- 音频输出：本地 aplay 播放（LocalPlayback），不再向盒子下发 PCM；
- 日志：WS 推 PC 日志采集端口（source=speech），队列 + 独立 sender 不阻塞事件循环；
- 对外接口保持不变：/health、/v1/asr、/v1/tts、/v1/tts/cancel、/v1/events。

改动本文件需同步 src 同名文件（反之亦然），见 speech/AGENTS.md 同步纪律。
"""

from __future__ import annotations

import asyncio
import faulthandler
import sys
import time
import uuid
import wave
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
from audio_io import CaptureAudioIO
from config import SpeechConfig
from engines.base import create_wake_word_engine
from engines.kws_wakeup import kws_model_ready
from engines.piper_tts import PiperTTS
from engines.qwen3_asr import Qwen3ASR
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from log_push import WsLogPushSink
from loguru import logger
from playback import LocalPlayback
from protocol import AgentEvent, AsrRequest, AsrResponse, TtsCancelRequest, TtsRequest, TtsResponse
from session import RealtimeSession


class AgentEventBus:
    """Fan-out events to subscribed Agent WebSockets."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def subscribe(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def unsubscribe(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def publish(self, event: AgentEvent) -> None:
        payload = event.model_dump_json(exclude_none=True)
        dead: set[WebSocket] = set()
        for client in self._clients:
            try:
                await client.send_text(payload)
            except Exception:
                dead.add(client)
        for client in dead:
            self._clients.discard(client)


def dump_asr_debug_wav(dump_dir: Path, audio: np.ndarray, sample_rate: int) -> Path:
    """把喂给 ASR 的 VAD 段存为 16bit 单声道 wav（issue #237 取证：回放确切输入定位乱码）。

    由 AUBO_SPEECH_DEBUG_DUMP_DIR 开关控制，仅在 speech_end 解码前调用。
    """
    dump_dir.mkdir(parents=True, exist_ok=True)
    path = dump_dir / f"asr_dump_{datetime.now():%Y%m%d_%H%M%S_%f}.wav"
    pcm16 = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm16.tobytes())
    return path


class SpeechPipeline:
    """Orchestrates wake word, VAD, ASR, and TTS locally on the box."""

    def __init__(self, config: SpeechConfig, bus: AgentEventBus) -> None:
        self.config = config
        self.bus = bus
        self.wake = create_wake_word_engine(
            engine=config.wakeup_engine,
            keyword_model_path=config.keyword_model_path,
            kws_model_dir=config.kws_model_dir,
            kws_keywords_file=config.kws_keywords_file,
            kws_threshold=config.kws_threshold,
            kws_num_threads=config.kws_num_threads,
            kws_precision=config.kws_precision,
        )
        self.asr = Qwen3ASR(
            model_dir=config.asr_model_dir,
            num_threads=config.asr_num_threads,
            provider=config.asr_provider,
        )
        if not self.asr.init_asr_engine():
            raise RuntimeError("failed to initialize Qwen3ASR engine")
        self.tts = PiperTTS(
            model_path=config.tts_model_path,
            config_path=config.tts_config_path,
            length_scale=config.tts_length_scale,
            noise_scale=config.tts_noise_scale,
            noise_w=config.tts_noise_w,
        )
        self.session = RealtimeSession(
            vad_path=str(config.vad_model_path),
            sr=config.sample_rate,
            threshold=config.vad_threshold,
            min_speech_ms=config.vad_min_speech_ms,
            min_silence_ms=config.vad_min_silence_ms,
        )
        self.audio = CaptureAudioIO(
            sample_rate=config.sample_rate,
            blocksize=config.bridge_chunk_samples,
            channels=config.channels,
            dtype="int16",
        )
        self.playback = LocalPlayback()
        self._wakeup_enabled = True
        self._last_vad_status: str = "listening"
        self._last_chunk_ts: float = 0.0
        self._audio_started_ts: float = 0.0
        # TTS 串行化（防止连续/并发播报的 PCM 流交叉与回执串话）
        self._tts_lock: asyncio.Lock = asyncio.Lock()
        # 固定唤醒应答：加载预合成 WAV（随部署传输），唤醒时直接播放
        self._wakeup_reply: tuple[np.ndarray, int] | None = None
        self._vad_suppress_until: float = 0.0
        if config.wakeup_reply_path is not None:
            self.load_wakeup_reply(str(config.wakeup_reply_path))

    def load_wakeup_reply(self, path_str: str) -> None:
        """加载预合成唤醒应答 WAV（公开 seam；构造时若配置了 wakeup_reply_path 亦调用）。"""
        try:
            with wave.open(path_str, "rb") as handle:
                reply_sr = handle.getframerate()
                reply_pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
            self._wakeup_reply = (reply_pcm, reply_sr)
            logger.info(f"wakeup reply loaded: {path_str}")
        except Exception as exc:
            logger.warning(f"wakeup reply load failed: {exc}")

    @property
    def wakeup_enabled(self) -> bool:
        """唤醒监听是否开启（只读快照；唤醒命中后置 False，ASR 收口后复位 True）。"""
        return self._wakeup_enabled

    @property
    def vad_suppress_until(self) -> float:
        """VAD 抑制窗口截止的单调时钟时间戳（只读快照；0 表示无抑制）。"""
        return self._vad_suppress_until

    @property
    def last_chunk_ts(self) -> float:
        """gap 归因基准的单调时钟时间戳（只读快照；0 表示尚未建立基准）。

        语义：距上一块开始处理的时长。0 出现在采集启动前、重连后以及
        speech_end 解码/卸载处理完成后（本机自身耗时不计入 gap）。
        """
        return self._last_chunk_ts

    @property
    def audio_ready(self) -> bool:
        """本地音频链路是否可用（等价于 PC 端 bridge 已连接）。"""
        return True

    async def run_audio_capture(self) -> None:
        """本地麦克风采集循环：每个 PCM 块直接进入推理管线。"""
        self.audio.start()
        self._audio_started_ts = time.monotonic()
        self._last_chunk_ts = 0.0
        logger.info("Local audio capture started")
        try:
            async for chunk in self.audio.capture_iter():
                await self.on_bridge_pcm(chunk.astype(np.int16).tobytes())
        finally:
            self.audio.stop()

    async def on_bridge_pcm(self, pcm_bytes: bytes) -> None:
        now = time.monotonic()
        if not self._last_chunk_ts:
            self._last_chunk_ts = now
        else:
            gap = now - self._last_chunk_ts
            if gap > 0.5:
                logger.warning(f"audio chunk gap: {gap:.2f}s (排查盒子侧/负载)")
            self._last_chunk_ts = now
        pcm = np.frombuffer(pcm_bytes, dtype=np.int16)

        # 1. Wake word detection
        if self._wakeup_enabled:
            _t0 = time.monotonic()
            loop = asyncio.get_running_loop()
            keyword_index = await loop.run_in_executor(None, self.wake.process, pcm)
            _cost = time.monotonic() - _t0
            if _cost > 0.2:
                logger.warning(f"wake.process blocked {_cost:.2f}s")
            if keyword_index >= 0:
                logger.info("Wake word detected, start listening")
                await self._emit_wakeup()
                self._wakeup_enabled = False
                self.session.reset()
                if self._wakeup_reply is not None:
                    asyncio.create_task(self.play_wakeup_reply())

        # 2. VAD / streaming ASR buffer (only after wake word)
        if not self._wakeup_enabled:
            if time.monotonic() < self._vad_suppress_until:
                return
            if self._vad_suppress_until:
                self.session.reset()
                self._vad_suppress_until = 0.0
            status = await asyncio.get_running_loop().run_in_executor(
                None, self.session.push_chunk, pcm.astype(np.float32) / 32768.0
            )
            if status == "speech_start" and self._last_vad_status != "speech_start":
                logger.info("VAD: speech start")
            self._last_vad_status = status
            if status == "speech_end":
                audio = self.session.get_audio()
                if self.config.debug_dump_dir is not None:
                    dump_path = await asyncio.get_running_loop().run_in_executor(
                        None, dump_asr_debug_wav, self.config.debug_dump_dir, audio, self.config.sample_rate
                    )
                    logger.info(f"ASR debug wav dumped: {dump_path}")
                logger.info(f"VAD: speech end, {len(audio) / self.config.sample_rate:.2f}s audio, decoding...")
                _decode_t0 = time.monotonic()
                text = await asyncio.get_running_loop().run_in_executor(None, self.asr.decode, audio)
                _decode_cost = time.monotonic() - _decode_t0
                if _decode_cost > 0.5:
                    logger.warning(f"ASR decode took {_decode_cost:.2f}s (本机解码耗时)")
                logger.info(f"ASR result: {text!r}")
                # 区分「引擎失败」与「正常空识别」：decode 返空串 + 识别器未加载 = 引擎不可用
                # （懒重建/卸载后重新初始化失败），发布 asr.failed 让 Agent 侧可感知（issue #1058）。
                # 须在 unload_asr 前读取：卸载会销毁识别器，其后 is_loaded 恒为 False。
                engine_unavailable = not text and not self.asr.is_loaded
                await self.unload_asr()
                if engine_unavailable:
                    logger.error("ASR engine unavailable, publishing asr.failed")
                    await self.bus.publish(
                        AgentEvent(
                            event="asr.failed",
                            session_id=str(uuid.uuid4()),
                            error_code="ASR_ENGINE_UNAVAILABLE",
                            message="Qwen3ASR engine not loaded, decode returned empty result",
                            retryable=True,
                            input_mode="live_capture",
                            record_seconds=len(audio) / self.config.sample_rate,
                            sample_rate=self.config.sample_rate,
                        )
                    )
                else:
                    await self.bus.publish(
                        AgentEvent(
                            event="asr.final",
                            session_id=str(uuid.uuid4()),
                            text=text,
                            input_mode="live_capture",
                            record_seconds=len(audio) / self.config.sample_rate,
                            sample_rate=self.config.sample_rate,
                        )
                    )
                # Re-enable wake word listening after processing a command
                self._wakeup_enabled = True
                self.session.reset()
                # 重置 gap 基准：decode/unload/publish 属本机自身处理耗时（采集循环被
                # 串行 await 阻塞，期间采集到的帧排队），不计入下一包的"盒子侧/负载"gap；
                # 慢解码由上方 ASR decode took 显式归因。其余路径的 gap 探测面不变。
                self._last_chunk_ts = 0.0
            elif status == "interrupt":
                await self.cancel_tts("wakeup")

    async def unload_asr(self) -> None:
        """解码完成后卸载 ASR 引擎释放内存（CPU 常驻时无显存语义，仅释放 session）。"""
        if self.config.asr_idle_unload_s <= 0:
            return
        await asyncio.get_running_loop().run_in_executor(None, self.asr.unload)
        logger.info("ASR engine unloaded after decode")

    async def _emit_wakeup(self) -> None:
        await self.bus.publish(
            AgentEvent(
                event="wakeup.detected",
                session_id=str(uuid.uuid4()),
                wakeup_source=self.config.wakeup_engine,
            )
        )

    async def play_wakeup_reply(self) -> None:
        """本地播放预合成唤醒应答，并抑制 VAD 回声。"""
        if self._wakeup_reply is None:
            return
        logger.info("wakeup reply task start")
        pcm, sr = self._wakeup_reply
        seq = self.playback.next_playback_seq()
        self._vad_suppress_until = time.monotonic() + len(pcm) / sr + 0.4
        try:
            await self.playback.send_playback(pcm, sr, seq)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"wakeup reply send failed: {exc}")
            return
        # 待唤醒应答真实播完再追加抑制窗口，兜底回声尾音（issue #237 bug 2）
        await self.playback.wait_playback_done(seq, timeout=len(pcm) / sr + 5.0)
        self._vad_suppress_until = max(self._vad_suppress_until, time.monotonic() + 0.4)
        logger.info("wakeup reply played locally")

    def on_playback_done(self, seq: int | None) -> None:
        """本地播放完成记账；播放结束后追加 VAD 抑制窗口，兜底回声尾音。

        与 src 侧 pc_service.on_playback_done 对齐（issue #237 bug 2）：
        播放完成时刻的真实抑制以前置的 duration 计算更可靠，
        避免喇叭回声被麦克风采集、VAD 误判、ASR 解码成乱码。
        """
        self.playback.on_playback_done(seq)
        if seq is not None:
            self._vad_suppress_until = max(self._vad_suppress_until, time.monotonic() + 0.4)

    def _load_wav_file(self, path_str: str) -> tuple[np.ndarray, int]:
        """读取预合成 WAV；跨设备路径按文件名映射到本服务素材目录。"""
        requested_path = Path(path_str)
        asset_name = path_str.replace("\\", "/").rsplit("/", 1)[-1]
        wav_path = requested_path if requested_path.is_file() else self.config.assets_dir / asset_name
        if not wav_path.exists() or wav_path.suffix.lower() != ".wav":
            raise FileNotFoundError(f"预合成语音文件不存在或不是 WAV: {path_str}（服务端解析为 {wav_path}）")
        with wave.open(str(wav_path), "rb") as handle:
            sr = handle.getframerate()
            pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
        return pcm, sr

    async def on_agent_tts(self, req: TtsRequest) -> TtsResponse:
        async with self._tts_lock:
            return await self.do_agent_tts(req)

    async def do_agent_tts(self, req: TtsRequest) -> TtsResponse:
        try:
            logger.info(f"TTS request: {req.text[:40]!r} request_id={req.request_id}")
            await self.bus.publish(
                AgentEvent(
                    event="tts.started",
                    session_id=req.request_id,
                    text=req.text,
                    backend=req.backend,
                    voice=req.voice,
                )
            )
            if req.text.startswith("__file__:"):
                pcm, sr = await asyncio.get_running_loop().run_in_executor(
                    None, self._load_wav_file, req.text[len("__file__:") :]
                )
            else:
                pcm, sr = await asyncio.get_running_loop().run_in_executor(None, self.tts.synthesize, req.text)
            duration_s = len(pcm) / sr
            duration_ms = duration_s * 1000
            played = self.audio_ready
            if played:
                seq = self.playback.next_playback_seq()
                self._vad_suppress_until = time.monotonic() + duration_s + 0.4
                await self.playback.send_playback(pcm, sr, seq)
                if not await self.playback.wait_playback_done(seq, timeout=duration_s + 5.0):
                    logger.warning(f"playback_done 回执超时 (seq={seq})，按已播完处理")
                else:
                    logger.info(f"TTS playback finished (seq={seq}, duration={duration_s:.2f}s)")
                    # 真实播完后追加抑制窗口，兜底喇叭回声尾音（issue #237 bug 2）：
                    # 播放前按 duration 提前算的窗口可能早于实际播完回归，导致回声漏进 VAD 被 ASR 解码成乱码。
                    self._vad_suppress_until = max(self._vad_suppress_until, time.monotonic() + 0.4)
            await self.bus.publish(
                AgentEvent(
                    event="tts.finished",
                    session_id=req.request_id,
                    text=req.text,
                    backend=req.backend,
                    voice=req.voice,
                    duration_ms=duration_ms,
                )
            )
            return TtsResponse(
                ok=True,
                result_digest={
                    "tool_name": "tts",
                    "summary": "tts ok",
                    "spoken_text": req.text,
                    "tts_source": "box_speech_service",
                    "tts_backend": req.backend,
                    "tts_voice": req.voice,
                    "duration_ms": duration_ms,
                    "played": played,
                },
            )
        except Exception as exc:
            logger.exception("TTS failed")
            await self.bus.publish(
                AgentEvent(
                    event="tts.finished",
                    session_id=req.request_id,
                    text=req.text,
                    backend=req.backend,
                    voice=req.voice,
                    duration_ms=0,
                )
            )
            return TtsResponse(
                ok=False,
                error_code="TTS_ENGINE_UNAVAILABLE",
                message=str(exc),
                result_digest={"tool_name": "tts", "tts_source": "box_speech_service"},
            )

    async def cancel_tts(self, source: str = "box_client") -> None:
        logger.info(f"TTS cancel requested (source={source})")
        self.playback.mark_all_done()
        self._vad_suppress_until = 0.0
        await self.playback.cancel_playback()
        await self.bus.publish(
            AgentEvent(
                event="tts.cancelled",
                session_id=str(uuid.uuid4()),
                cancel_source=source,
            )
        )


async def _loop_watchdog(dump_dir: Path, interval_s: float = 5.0, dump_threshold_s: float = 15.0) -> None:
    """事件循环看门狗（冻结取证）：心跳 + faulthandler C 级定时器 dump 栈。"""
    dump_dir.mkdir(parents=True, exist_ok=True)
    dump_file = open(  # noqa: SIM115 - 生命周期与看门狗一致
        dump_dir / f"loop_dump_{datetime.now():%Y%m%d_%H%M%S}.txt", "a", encoding="utf-8"
    )
    faulthandler.dump_traceback_later(dump_threshold_s, file=dump_file)
    last = time.monotonic()
    try:
        while True:
            await asyncio.sleep(interval_s)
            now = time.monotonic()
            lag = now - last - interval_s
            last = now
            faulthandler.cancel_dump_traceback_later()
            faulthandler.dump_traceback_later(dump_threshold_s, file=dump_file)
            if lag > dump_threshold_s:
                logger.error(f"event loop frozen {lag:.1f}s, thread stacks dumped to {dump_file.name}")
            elif lag > 1.0:
                logger.warning(f"event loop lag: {lag:.2f}s")
            else:
                logger.debug("box hb alive")
    finally:
        faulthandler.cancel_dump_traceback_later()
        is_empty = dump_file.tell() == 0
        dump_file.close()
        if is_empty:
            Path(dump_file.name).unlink(missing_ok=True)


_pipeline: SpeechPipeline | None = None
_bus: AgentEventBus | None = None
_config: SpeechConfig | None = None


def get_config() -> SpeechConfig:
    return _config or SpeechConfig()


def get_pipeline() -> SpeechPipeline | None:
    """当前进程内 SpeechPipeline 实例的公开只读访问器（create_app lifespan 内非 None）。"""
    return _pipeline


def create_app(config: SpeechConfig | None = None) -> FastAPI:
    global _config, _bus, _pipeline
    _config = config or SpeechConfig()
    _bus = AgentEventBus()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        global _pipeline
        # 日志推送：队列 + 独立 sender（不阻塞事件循环），推 PC 日志采集端口
        log_sink = WsLogPushSink(_config.bridge_target_host, _config.log_ingest_port)
        await log_sink.start()
        sink_id = logger.add(log_sink, level="INFO")
        try:
            _pipeline = SpeechPipeline(_config, _bus)
            logger.info("Box speech pipeline ready")
            capture_task = asyncio.create_task(_pipeline.run_audio_capture())
            watchdog_task = asyncio.create_task(_loop_watchdog(Path("data/logs")))
            try:
                yield
            finally:
                capture_task.cancel()
                try:
                    await capture_task
                except asyncio.CancelledError:
                    pass
                watchdog_task.cancel()
                try:
                    await watchdog_task
                except asyncio.CancelledError:
                    pass
                await _pipeline.playback.close()
                _pipeline = None
        finally:
            logger.remove(sink_id)

    app = FastAPI(lifespan=lifespan)

    @app.get("/health")
    async def health():
        if _config.wakeup_engine == "kws":
            keyword_ok = kws_model_ready(_config.kws_model_dir, _config.kws_keywords_file, _config.kws_precision)
        else:
            keyword_ok = Path(_config.keyword_model_path).exists()
        checks = {
            "pipeline": _pipeline is not None,
            "vad": Path(_config.vad_model_path).exists(),
            "keyword": keyword_ok,
            "asr_encoder": Path(_config.asr_model_dir / "encoder.int8.onnx").exists(),
            "tts": Path(_config.tts_model_path).exists(),
        }
        ready = all(checks.values())
        return {
            "ready": ready,
            "checks": checks,
            "service": "box_speech_service",
            "version": "0.1.0",
            "provider": "cpu",
        }

    @app.post("/v1/asr")
    async def asr(req: AsrRequest):
        if _pipeline is None:
            return JSONResponse(
                status_code=503,
                content=AsrResponse(
                    ok=False,
                    error_code="SPEECH_SERVICE_UNAVAILABLE",
                    message="pipeline not ready",
                    result_digest={"tool_name": "asr"},
                ).model_dump(),
            )
        return AsrResponse(
            ok=True,
            message="asr request accepted; results delivered via /v1/events",
            result_digest={
                "tool_name": "asr",
                "summary": "asr ok",
                "asr_source": "box_speech_service",
                "input_mode": req.mode,
            },
        )

    @app.post("/v1/tts")
    async def tts(req: TtsRequest):
        if _pipeline is None:
            return JSONResponse(
                status_code=503,
                content=TtsResponse(
                    ok=False,
                    error_code="SPEECH_SERVICE_UNAVAILABLE",
                    message="pipeline not ready",
                    result_digest={"tool_name": "tts"},
                ).model_dump(),
            )
        return await _pipeline.on_agent_tts(req)

    @app.post("/v1/tts/cancel")
    async def tts_cancel(req: TtsCancelRequest):
        if _pipeline:
            await _pipeline.cancel_tts(req.cancel_source)
        return {"ok": True, "message": "tts cancel accepted"}

    @app.websocket("/v1/events")
    async def events(ws: WebSocket):
        await _bus.subscribe(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            _bus.unsubscribe(ws)

    # 注意：无 /v1/audio —— 盒子端推理音频采集/播放全部本地完成，不经过 WS。
    return app


def run_box_service() -> None:
    """盒子端入口：stderr 供 journald，日志 WS 推送在 lifespan 内启动。"""
    import uvicorn

    config = SpeechConfig()
    logger.remove()
    logger.add(sys.stderr, level="WARNING")
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.pc_host,
        port=config.pc_http_port,
    )


if __name__ == "__main__":
    run_box_service()
