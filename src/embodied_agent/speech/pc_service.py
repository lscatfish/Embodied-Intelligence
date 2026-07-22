"""PC speech service: wake word, VAD, ASR, TTS, and Agent API."""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from loguru import logger

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.engines.piper_tts import PiperTTS
from embodied_agent.speech.engines.porcupine_wakeup import PorcupineWakeWord
from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR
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
        self.wake = PorcupineWakeWord(
            keyword_path=config.porcupine_keyword_path,
            access_key=config.porcupine_access_key,
            model_path=config.porcupine_model_path,
            sensitivity=config.porcupine_sensitivity,
        )
        self.asr = Qwen3ASR(
            model_dir=config.asr_model_dir,
            sample_rate=config.sample_rate,
            feature_dim=config.asr_feature_dim,
            decoding_method=config.asr_decoding_method,
            num_threads=config.asr_num_threads,
            provider=config.asr_provider,
        )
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
        self._current_tts_cancel: asyncio.Event | None = None
        self._wakeup_enabled = True
        self._wake_buffer = np.array([], dtype=np.int16)

    async def on_bridge_pcm(self, pcm_bytes: bytes) -> None:
        pcm = np.frombuffer(pcm_bytes, dtype=np.int16)

        # 1. Wake word detection (stateless per Porcupine frame)
        if self._wakeup_enabled:
            self._wake_buffer = np.concatenate([self._wake_buffer, pcm])
            frame_len = self.wake.frame_length
            while len(self._wake_buffer) >= frame_len:
                frame = self._wake_buffer[:frame_len]
                self._wake_buffer = self._wake_buffer[frame_len:]
                keyword_index = self.wake.process(frame)
                if keyword_index >= 0:
                    await self._emit_wakeup()
                    self._wakeup_enabled = False
                    self.session.reset()
                    break

        # 2. VAD / streaming ASR buffer (only after wake word)
        if not self._wakeup_enabled:
            status = self.session.push_chunk(pcm.astype(np.float32) / 32768.0)
            if status == "speech_end":
                audio = self.session.get_audio()
                text = self.asr.decode(audio)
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

    async def _emit_wakeup(self) -> None:
        await self.bus.publish(
            AgentEvent(
                event="wakeup.detected",
                session_id=str(uuid.uuid4()),
                wakeup_source="porcupine_keyword",
            )
        )

    async def on_agent_tts(self, req: TtsRequest) -> TtsResponse:
        self._current_tts_cancel = asyncio.Event()
        try:
            await self.bus.publish(
                AgentEvent(
                    event="tts.started",
                    session_id=req.request_id,
                    text=req.text,
                    backend=req.backend,
                    voice=req.voice,
                )
            )
            pcm, sr = self.tts.synthesize(req.text)
            duration_ms = len(pcm) / sr * 1000
            if self.bridge_ws:
                await self.bridge_ws.send_text(
                    PlaybackControl(
                        type="playback_start",
                        sample_rate=sr,
                        channels=1,
                        sample_width=2,
                    ).model_dump_json(exclude_none=True)
                )
                await self.bridge_ws.send_bytes(pcm.tobytes())
                await self.bridge_ws.send_text(PlaybackControl(type="playback_end").model_dump_json(exclude_none=True))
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
        finally:
            self._current_tts_cancel = None

    async def cancel_tts(self, source: str = "pc_client") -> None:
        if self._current_tts_cancel:
            self._current_tts_cancel.set()
        if self.bridge_ws:
            await self.bridge_ws.send_text(PlaybackControl(type="cancel_playback").model_dump_json(exclude_none=True))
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
        ready = (
            _pipeline is not None
            and Path(_config.vad_model_path).exists()
            and Path(_config.porcupine_keyword_path).exists()
        )
        return {
            "ready": ready,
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
        try:
            async for message in ws:
                if isinstance(message, bytes):
                    await _pipeline.on_bridge_pcm(message)
                else:
                    try:
                        hello = BridgeHello.model_validate_json(message)
                        logger.info(f"Bridge hello: {hello}")
                    except Exception:
                        logger.warning(f"Unexpected text from bridge: {message!r}")
        except WebSocketDisconnect:
            pass
        finally:
            _pipeline.bridge_ws = None

    return app


def run_pc_service() -> None:
    import uvicorn

    config = SpeechConfig()
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.pc_host,
        port=config.pc_http_port,
    )


if __name__ == "__main__":
    run_pc_service()
