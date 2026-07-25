"""PC speech service: wake word, VAD, ASR, TTS, and Agent API."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
import wave
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from loguru import logger

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.engines.base import create_wake_word_engine
from embodied_agent.speech.engines.piper_tts import PiperTTS
from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR
from embodied_agent.speech.gpu import gpu_utilization_percent
from embodied_agent.speech.protocol import (
    AgentEvent,
    AsrRequest,
    AsrResponse,
    BridgeHello,
    PlaybackControl,
    TtsCancelRequest,
    TtsRequest,
    TtsResponse,
)
from embodied_agent.speech.session import RealtimeSession

try:
    from websockets.asyncio.server import serve as _legacy_unused  # noqa: F401

    WS_ASYNC_SERVER = True
except Exception:
    WS_ASYNC_SERVER = False  # pragma: no cover


class _JsonFileSink:
    """loguru sink：写统一 JSONL 到文件，供前端日志查看器 tail。

    输出 {time, level, message, source:"speech"}，时间戳与 AgentLogger 一致（naive 本地 ISO 毫秒）。
    """

    def __init__(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._file = open(path, "a", encoding="utf-8")

    def __call__(self, message) -> None:
        record = message.record
        level = record["level"].name.lower()
        if level == "critical":
            level = "error"
        entry = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "level": level,
            "message": str(record["message"]),
            "source": "speech",
        }
        self._file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._file.flush()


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


class SpeechPipeline:
    """Orchestrates wake word, VAD, ASR, and TTS on the PC."""

    def __init__(self, config: SpeechConfig, bus: AgentEventBus) -> None:
        self.config = config
        self.bus = bus
        self.wake = create_wake_word_engine(
            engine=config.wakeup_engine,
            keyword_model_path=config.keyword_model_path,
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
        self.bridge_ws: WebSocket | None = None
        self._wakeup_enabled = True
        self._last_vad_status: str = "listening"
        self._last_chunk_ts: float = 0.0
        # TTS 串行化（防止连续/并发播报的 PCM 流交叉与回执串话）
        self._tts_lock: asyncio.Lock = asyncio.Lock()
        # bridge_ws 发送串行化（cancel 与 PCM 发送不并发）
        self._bridge_send_lock: asyncio.Lock = asyncio.Lock()
        # 播放完成回执（bridge 的 aplay 退出后回发 playback_done，带 seq 回显）
        self._playback_seq: int = 0
        self._playback_done_seq: int = 0
        self._playback_done_event: asyncio.Event = asyncio.Event()
        # 固定唤醒应答：加载预合成 WAV（随仓库分发），唤醒时直接发送
        self._wakeup_reply: tuple[np.ndarray, int] | None = None
        self._vad_suppress_until: float = 0.0
        self._decode_seq: int = 0
        self._asr_idle_task: asyncio.Task | None = None
        if config.wakeup_reply_path is not None:
            try:
                with wave.open(str(config.wakeup_reply_path), "rb") as handle:
                    reply_sr = handle.getframerate()
                    reply_pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
                self._wakeup_reply = (reply_pcm, reply_sr)
                logger.info(f"wakeup reply loaded: {config.wakeup_reply_path}")
            except Exception as exc:
                logger.warning(f"wakeup reply load failed: {exc}")

    async def on_bridge_pcm(self, pcm_bytes: bytes) -> None:
        now = time.monotonic()
        if self._last_chunk_ts and now - self._last_chunk_ts > 0.5:
            logger.warning(f"bridge chunk gap: {now - self._last_chunk_ts:.2f}s")
        self._last_chunk_ts = now
        pcm = np.frombuffer(pcm_bytes, dtype=np.int16)

        # 1. Azure keyword wake word detection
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
                    asyncio.create_task(self._play_wakeup_reply())

        # 2. VAD / streaming ASR buffer (only after wake word)
        if not self._wakeup_enabled:
            # 唤醒应答播放期间抑制 VAD，避免麦克风把应答回声当成命令
            if time.monotonic() < self._vad_suppress_until:
                return
            if self._vad_suppress_until:
                self.session.reset()  # 丢弃抑制窗口内可能捕获的回声
                self._vad_suppress_until = 0.0
            status = await asyncio.get_running_loop().run_in_executor(
                None, self.session.push_chunk, pcm.astype(np.float32) / 32768.0
            )
            if status == "speech_start" and self._last_vad_status != "speech_start":
                logger.info("VAD: speech start")
            self._last_vad_status = status
            if status == "speech_end":
                self._decode_seq += 1  # 有新的解码活动，取消挂起的闲置卸载
                audio = self.session.get_audio()
                logger.info(f"VAD: speech end, {len(audio) / self.config.sample_rate:.2f}s audio, decoding...")
                text = await asyncio.get_running_loop().run_in_executor(None, self.asr.decode, audio)
                logger.info(f"ASR result: {text!r}")
                self._schedule_asr_unload()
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
            elif status == "interrupt":
                await self.cancel_tts("wakeup")

    def _schedule_asr_unload(self) -> None:
        """Unload the ASR engine after an idle timeout to release GPU memory.

        GPU 闸门：卸载（cudaFree）会同步等待 GPU，忙时执行会长时间持有 GIL
        冻结整个语音进程（304s 卡死事故根因）。因此到点后先查 GPU 利用率，
        忙（如 LM Studio 生成中）则按 asr_unload_retry_s 推迟重查，闲才卸载。
        """
        timeout = self.config.asr_idle_unload_s
        if timeout <= 0:
            return
        if self._asr_idle_task is not None:
            self._asr_idle_task.cancel()
        seq = self._decode_seq

        async def _do() -> None:
            try:
                await asyncio.sleep(timeout)
                if seq != self._decode_seq:
                    return  # 期间有新的解码，放弃本次卸载
                loop = asyncio.get_running_loop()
                threshold = self.config.asr_unload_gpu_threshold
                while seq == self._decode_seq:
                    util = await loop.run_in_executor(None, gpu_utilization_percent)
                    if util is None or util < threshold:
                        break  # 查询失败按空闲处理（保持旧行为）；空闲则卸载
                    logger.info(f"GPU 利用率 {util}%（≥{threshold}%），ASR 卸载推迟 {self.config.asr_unload_retry_s}s")
                    await asyncio.sleep(self.config.asr_unload_retry_s)
                if seq != self._decode_seq:
                    return  # 等待 GPU 空闲期间有新的解码，放弃本次卸载
                await loop.run_in_executor(None, self.asr.unload)
                logger.info("ASR engine unloaded after idle, GPU memory released")
            except asyncio.CancelledError:
                pass

        self._asr_idle_task = asyncio.create_task(_do())

    async def _emit_wakeup(self) -> None:
        await self.bus.publish(
            AgentEvent(
                event="wakeup.detected",
                session_id=str(uuid.uuid4()),
                wakeup_source="azure_keyword",
            )
        )

    async def _play_wakeup_reply(self) -> None:
        """Send the pre-synthesized acknowledgment audio to the EAI_BOX."""
        if self._wakeup_reply is None or self.bridge_ws is None:
            return
        logger.info("wakeup reply task start")  # 任务起跑时间：区分"任务没排上"与"发送卡住"
        pcm, sr = self._wakeup_reply
        # 抑制窗口 = 音频时长 + 网络/aplay 缓冲余量
        self._vad_suppress_until = time.monotonic() + len(pcm) / sr + 0.4
        await self._send_pcm_to_bridge(pcm, sr, self._next_playback_seq())
        logger.info("wakeup reply sent to bridge")

    def _next_playback_seq(self) -> int:
        self._playback_seq += 1
        return self._playback_seq

    def on_playback_done(self, seq: int | None) -> None:
        """bridge 回发 playback_done：按 seq 记账，唤醒等待中的 on_agent_tts。"""
        if seq is None:
            return  # 旧版 bridge 无 seq，忽略（等待方走超时兜底）
        logger.info(f"playback_done received (seq={seq})")
        if seq > self._playback_done_seq:
            self._playback_done_seq = seq
            self._playback_done_event.set()
        # 真实播完后再留 0.4s 余量，避免播报尾巴被采成回声
        self._vad_suppress_until = max(self._vad_suppress_until, time.monotonic() + 0.4)

    async def _wait_playback_done(self, seq: int, timeout: float) -> bool:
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

    @staticmethod
    def _load_wav_file(path_str: str) -> tuple[np.ndarray, int]:
        """读取预合成 WAV 文件，返回 (int16 PCM, sample_rate)。"""
        wav_path = Path(path_str)
        if not wav_path.exists() or wav_path.suffix.lower() != ".wav":
            raise FileNotFoundError(f"预合成语音文件不存在或不是 WAV: {path_str}")
        with wave.open(str(wav_path), "rb") as handle:
            sr = handle.getframerate()
            pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
        return pcm, sr

    async def _send_pcm_to_bridge(self, pcm: np.ndarray, sr: int, seq: int) -> None:
        """发送 playback_start + PCM + playback_end 到 bridge（发送串行化，带 seq）。

        发送耗时超过 0.5s 记 warning：区分"盒子接收阻塞（背压）"与"本进程冻结"——
        89s 黑洞排查的关键证据点。
        """
        assert self.bridge_ws is not None
        _t0 = time.monotonic()
        async with self._bridge_send_lock:
            await self.bridge_ws.send_text(
                PlaybackControl(
                    type="playback_start", sample_rate=sr, channels=1, sample_width=2, seq=seq
                ).model_dump_json(exclude_none=True)
            )
            logger.info(f"playback frame sent: start (seq={seq})")
            await self.bridge_ws.send_bytes(pcm.tobytes())
            logger.info(f"playback frame sent: pcm {len(pcm) * 2}B (seq={seq})")
            await self.bridge_ws.send_text(PlaybackControl(type="playback_end").model_dump_json(exclude_none=True))
            logger.info(f"playback frame sent: end (seq={seq})")
        _cost = time.monotonic() - _t0
        if _cost > 0.5:
            logger.warning(f"playback PCM send blocked {_cost:.2f}s (seq={seq}, 盒子接收阻塞/背压)")

    async def on_agent_tts(self, req: TtsRequest) -> TtsResponse:
        # TTS 串行化：连续/并发播报不会交叉 PCM 流，回执按 seq 一一对应
        async with self._tts_lock:
            return await self._do_agent_tts(req)

    async def _do_agent_tts(self, req: TtsRequest) -> TtsResponse:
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
            # __file__: 前缀 = 预合成 WAV 直接播放，跳过 Piper 合成
            if req.text.startswith("__file__:"):
                pcm, sr = self._load_wav_file(req.text[len("__file__:"):])
            else:
                pcm, sr = await asyncio.get_running_loop().run_in_executor(None, self.tts.synthesize, req.text)
            duration_s = len(pcm) / sr
            duration_ms = duration_s * 1000
            played = self.bridge_ws is not None
            if played:
                seq = self._next_playback_seq()
                # 播报期间抑制 VAD，避免麦克风把机器人自己的播报当成命令
                self._vad_suppress_until = time.monotonic() + duration_s + 0.4
                await self._send_pcm_to_bridge(pcm, sr, seq)
                # 等 bridge 真实播完（aplay 退出回执，按 seq 匹配）；超时兜底防旧版 bridge 无回执死等
                if not await self._wait_playback_done(seq, timeout=duration_s + 5.0):
                    logger.warning(f"playback_done 回执超时 (seq={seq})，按已播完处理")
                else:
                    logger.info(f"TTS playback finished (seq={seq}, duration={duration_s:.2f}s)")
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
                    "tts_source": "pc_speech_service",
                    "tts_backend": req.backend,
                    "tts_voice": req.voice,
                    "duration_ms": duration_ms,
                    "played": played,
                },
            )
        except Exception as exc:
            logger.exception("TTS failed")
            return TtsResponse(
                ok=False,
                error_code="TTS_ENGINE_UNAVAILABLE",
                message=str(exc),
                result_digest={"tool_name": "tts", "tts_source": "pc_speech_service"},
            )

    async def cancel_tts(self, source: str = "pc_client") -> None:
        logger.info(f"TTS cancel requested (source={source})")
        # 解除 on_agent_tts 的播放等待（标记当前所有播放为已完成）
        self._playback_done_seq = self._playback_seq
        self._playback_done_event.set()
        self._vad_suppress_until = 0.0  # 播报被打断，立即恢复 VAD 监听
        if self.bridge_ws:
            async with self._bridge_send_lock:
                await self.bridge_ws.send_text(
                    PlaybackControl(type="cancel_playback").model_dump_json(exclude_none=True)
                )
        await self.bus.publish(
            AgentEvent(
                event="tts.cancelled",
                session_id=str(uuid.uuid4()),
                cancel_source=source,
            )
        )


_pipeline: SpeechPipeline | None = None
_bus: AgentEventBus | None = None
_config: SpeechConfig | None = None


def get_config() -> SpeechConfig:
    return _config or SpeechConfig()


def create_app(config: SpeechConfig | None = None) -> FastAPI:
    global _config, _bus, _pipeline
    _config = config or SpeechConfig()
    _bus = AgentEventBus()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        global _pipeline
        _pipeline = SpeechPipeline(_config, _bus)
        yield
        _pipeline = None

    app = FastAPI(lifespan=lifespan)

    @app.get("/health")
    async def health():
        checks = {
            "pipeline": _pipeline is not None,
            "vad": Path(_config.vad_model_path).exists(),
            "keyword": Path(_config.keyword_model_path).exists(),
            "asr_encoder": Path(_config.asr_model_dir / "encoder.int8.onnx").exists(),
            "tts": Path(_config.tts_model_path).exists(),
        }
        ready = all(checks.values())
        return {
            "ready": ready,
            "checks": checks,
            "service": "pc_speech_service",
            "version": "0.1.0",
            "provider": "real",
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
                "asr_source": "pc_speech_service",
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

    @app.websocket("/v1/audio")
    async def audio_bridge(ws: WebSocket):
        await ws.accept()
        if _pipeline is None:
            await ws.close(code=1011, reason="pipeline not ready")
            return
        _pipeline.bridge_ws = ws
        _pipeline._wakeup_enabled = True
        logger.info("Bridge connected (EAI_BOX audio WS)")
        try:
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    logger.info(f"Bridge disconnected (code={message.get('code')})")
                    break
                if message.get("bytes") is not None:
                    await _pipeline.on_bridge_pcm(message["bytes"])
                elif message.get("text") is not None:
                    try:
                        ctrl = PlaybackControl.model_validate_json(message["text"])
                        if ctrl.type == "playback_done":
                            _pipeline.on_playback_done(ctrl.seq)
                        continue
                    except Exception:
                        pass
                    try:
                        hello = BridgeHello.model_validate_json(message["text"])
                        logger.info(f"Bridge hello: {hello}")
                    except Exception:
                        logger.warning(f"Unexpected text from bridge: {message['text']!r}")
        except WebSocketDisconnect as exc:
            logger.info(f"Bridge disconnected (code={exc.code})")
        finally:
            # 仅当当前连接仍是本连接时才清理（快速重连后 bridge_ws 已是新连接）
            if _pipeline.bridge_ws is ws:
                _pipeline.bridge_ws = None

    return app


def run_pc_service() -> None:
    import uvicorn

    config = SpeechConfig()
    # 文件日志（供前端日志查看器 tail）；失败不阻塞语音服务
    try:
        speech_log = Path("data/logs") / f"speech_{datetime.now():%Y%m%d_%H%M%S}.log"
        logger.add(_JsonFileSink(str(speech_log)), level="INFO")
    except Exception as exc:  # noqa: BLE001 - 辅助日志降级
        logger.warning(f"speech 文件日志 sink 启动失败（不影响服务）：{exc}")
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.pc_host,
        port=config.pc_http_port,
    )


if __name__ == "__main__":
    run_pc_service()
