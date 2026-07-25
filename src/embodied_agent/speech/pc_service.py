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
                audio = self.session.get_audio()
                logger.info(f"VAD: speech end, {len(audio) / self.config.sample_rate:.2f}s audio, decoding...")
                text = await asyncio.get_running_loop().run_in_executor(None, self.asr.decode, audio)
                logger.info(f"ASR result: {text!r}")
                await self._unload_asr()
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

    async def _unload_asr(self) -> None:
        """解码完成后先卸载 ASR 引擎释放显存，再把识别结果发给客户端（保险方案）。

        cudaFree 会同步等待 GPU 上所有在飞 kernel（如 LLM 生成中）完成，
        Windows WDDM 驱动模型下跨进程等待被放大，可阻塞数十秒（304s/87s
        卡死事故根因）。把卸载放在"返回识别结果"之前的语义：
        - 此刻 Agent 还没收到文本、LLM 尚未开始生成，GPU 大概率空闲，卸载瞬时完成；
        - 万一撞上 GPU 忙，阻塞发生在"客户端还没拿到结果"阶段，只表现为这次
          识别慢，不会出现收到结果后 TTS/播报环节卡死；
        - 卸载完成后显存已释放，随后的 LLM 生成与 ASR 不再抢显存。
        """
        if self.config.asr_idle_unload_s <= 0:
            return  # 0 禁用卸载（显存常驻）
        await asyncio.get_running_loop().run_in_executor(None, self.asr.unload)
        logger.info("ASR engine unloaded after decode, GPU memory released")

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
        try:
            await self._send_pcm_to_bridge(pcm, sr, self._next_playback_seq())
        except Exception as exc:  # noqa: BLE001 - 唤醒应答是锦上添花，发送失败不影响主流程
            logger.warning(f"wakeup reply send failed: {exc}")
            return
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
        """发送 playback_start + PCM + playback_end 到 bridge（串行化、分片、超时重试）。

        设计背景（59s/87s 发送黑洞事故）：Wi-Fi 链路丢包时 TCP 重传退避会让单个大帧
        的 send 阻塞数十秒，期间 _tts_lock 被占、后续播报全部连累超时。对策：
        - PCM 分片（16KB/片）发送：小突发对丢包不敏感，且每片有进度日志可精确定位卡点；
        - 每次 send 带 5s 超时：超时不死等 TCP 退避；
        - 整段重发最多 3 次（box 收到重复 playback_start 会重置缓冲，天然幂等）；
        - 3 次都失败：主动关闭连接（触发 box 重连）并抛异常，由 _do_agent_tts 兜底
          发布 tts.finished，Agent 不会白等。
        """
        assert self.bridge_ws is not None
        data = pcm.tobytes()
        async with self._bridge_send_lock:
            for attempt in range(1, self._SEND_MAX_ATTEMPTS + 1):
                try:
                    await self._send_playback_frames(data, sr, seq)
                    return
                except (asyncio.TimeoutError, WebSocketDisconnect, OSError, RuntimeError) as exc:
                    logger.warning(
                        f"playback send attempt {attempt}/{self._SEND_MAX_ATTEMPTS} failed (seq={seq}): {exc}"
                    )
                    if attempt >= self._SEND_MAX_ATTEMPTS:
                        await self._close_bridge_ws()
                        raise
                    await asyncio.sleep(self._SEND_RETRY_BACKOFF_S)

    # PCM 分片大小（16KB）：大帧一次突发容易在 Wi-Fi 丢包时触发 TCP 重传黑洞
    _PCM_CHUNK_BYTES = 16 * 1024
    # 单次 send 超时：不死等 TCP 重传退避（退避可拖 60s+）
    _SEND_TIMEOUT_S = 5.0
    # 整段播放的最大重发次数
    _SEND_MAX_ATTEMPTS = 3
    # 重发间隔
    _SEND_RETRY_BACKOFF_S = 1.0

    async def _send_playback_frames(self, data: bytes, sr: int, seq: int) -> None:
        """完整发送一段播放帧（start + PCM 分片 + end）。任何一步超时/断线即抛异常。"""
        assert self.bridge_ws is not None
        _t0 = time.monotonic()
        await asyncio.wait_for(
            self.bridge_ws.send_text(
                PlaybackControl(
                    type="playback_start", sample_rate=sr, channels=1, sample_width=2, seq=seq
                ).model_dump_json(exclude_none=True)
            ),
            timeout=self._SEND_TIMEOUT_S,
        )
        total = len(data)
        sent = 0
        while sent < total:
            chunk = data[sent:sent + self._PCM_CHUNK_BYTES]
            await asyncio.wait_for(self.bridge_ws.send_bytes(chunk), timeout=self._SEND_TIMEOUT_S)
            sent += len(chunk)
            logger.info(f"playback pcm chunk sent: {sent}/{total}B (seq={seq})")
        await asyncio.wait_for(
            self.bridge_ws.send_text(PlaybackControl(type="playback_end").model_dump_json(exclude_none=True)),
            timeout=self._SEND_TIMEOUT_S,
        )
        _cost = time.monotonic() - _t0
        if _cost > 0.5:
            logger.warning(f"playback PCM send blocked {_cost:.2f}s (seq={seq}, 盒子接收阻塞/背压)")

    async def _close_bridge_ws(self) -> None:
        """主动关闭 bridge 连接（发送连续失败后触发 box 重连）。异常吞掉，状态由路由侧 finally 清理。"""
        ws = self.bridge_ws
        if ws is None:
            return
        try:
            await ws.close(code=1011)
        except Exception:  # noqa: BLE001 - 已处于坏连接，关闭失败无妨
            pass
        if self.bridge_ws is ws:
            self.bridge_ws = None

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
            # 兜底发布 tts.finished：Agent 按 request_id 等这个事件，
            # 失败路径不发它就会白等 30s 超时（59s 发送黑洞事故中 task_done 被连累的原因）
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


async def _loop_watchdog(dump_dir: Path, interval_s: float = 5.0, dump_threshold_s: float = 15.0) -> None:
    """事件循环看门狗（冻结取证）。

    背景：59s/87s/107s 播放发送黑洞的最终取证——wait_for 超时不触发（定时器排不上）
    + 盒子零字节收到（用户态缓冲没刷进 socket），都指向"事件循环被 native 调用持
    GIL 冻结"。机制：
    - 心跳：每 interval 记一次 "pc hb alive"，lag>1s 记 warning——心跳停 = 循环冻结；
    - faulthandler C 级定时器：每个心跳周期重新布防，若循环冻结超过 dump_threshold，
      由 C 线程在**冻结进行中** dump 全线程 Python 栈到 dump_dir/loop_dump_*.txt
      （不依赖事件循环，GIL 被持也能工作），直接给出持 GIL 的线程与调用点。
    """
    import faulthandler

    dump_dir.mkdir(parents=True, exist_ok=True)
    dump_file = open(  # noqa: SIM115 - 生命周期与看门狗一致，进程退出即关闭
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
            # 本轮没冻结：撤防再布防（冻结中超时未被撤防，C 定时器自动 dump）
            faulthandler.cancel_dump_traceback_later()
            faulthandler.dump_traceback_later(dump_threshold_s, file=dump_file)
            if lag > dump_threshold_s:
                logger.error(f"event loop frozen {lag:.1f}s, thread stacks dumped to {dump_file.name}")
            elif lag > 1.0:
                logger.warning(f"event loop lag: {lag:.2f}s")
            else:
                logger.info("pc hb alive")
    finally:
        faulthandler.cancel_dump_traceback_later()
        dump_file.close()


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
        # 循环看门狗（冻结取证）：任务必须持引用，防 GC 回收
        watchdog_task = asyncio.create_task(_loop_watchdog(Path("data/logs")))
        try:
            yield
        finally:
            watchdog_task.cancel()
            try:
                await watchdog_task
            except asyncio.CancelledError:
                pass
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
