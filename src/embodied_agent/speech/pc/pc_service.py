# SPDX-License-Identifier: Apache-2.0
"""PC speech service: wake word, VAD, ASR, TTS, and Agent API."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
import wave
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from loguru import logger

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.engines.base import create_wake_word_engine
from embodied_agent.speech.engines.kws_wakeup import kws_model_ready
from embodied_agent.speech.engines.piper_tts import PiperTTS
from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR
from embodied_agent.speech.pc.bridge import BridgeConnection
from embodied_agent.speech.pc.session import RealtimeSession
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
    """Orchestrates wake word, VAD, ASR, and TTS on the PC."""

    def __init__(
        self,
        config: SpeechConfig,
        bus: AgentEventBus,
        *,
        wakeup_enabled: bool = True,
        monotonic: Callable[[], float] = time.monotonic,
        send_retry_backoff_s: float | None = None,
    ) -> None:
        self.config = config
        self.bus = bus
        self._monotonic = monotonic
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
        self.bridge = BridgeConnection()
        if send_retry_backoff_s is not None:
            self.bridge.send_retry_backoff_s = send_retry_backoff_s
        self._wakeup_enabled = wakeup_enabled
        self._last_vad_status: str = "listening"
        self._last_chunk_ts: float = 0.0
        self._bridge_connected_ts: float = 0.0  # gap 归因：重连后首个包不计 gap
        # TTS 串行化（防止连续/并发播报的 PCM 流交叉与回执串话）
        self._tts_lock: asyncio.Lock = asyncio.Lock()
        # 固定唤醒应答：加载预合成 WAV（随仓库分发），唤醒时直接发送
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

        语义：距上一块开始处理的时长。0 出现在连接后首包之前、重连后以及
        speech_end 解码/卸载处理完成后（PC 自身耗时不计入 gap）。
        """
        return self._last_chunk_ts

    async def on_bridge_pcm(self, pcm_bytes: bytes) -> None:
        now = self._monotonic()
        if not self._last_chunk_ts:
            # 连接后首个包：建立时间基准，不计 gap（重连死窗由 Bridge disconnected/connected 记录）
            self._last_chunk_ts = now
        else:
            gap = now - self._last_chunk_ts
            if gap > 0.5:
                logger.warning(f"bridge chunk gap: {gap:.2f}s (连接内卡顿，排查盒子侧/网络)")
            self._last_chunk_ts = now
        pcm = np.frombuffer(pcm_bytes, dtype=np.int16)

        # 1. Wake word detection (engine per AUBO_SPEECH_WAKEUP_ENGINE)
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
            # 唤醒应答播放期间抑制 VAD，避免麦克风把应答回声当成命令
            if self._monotonic() < self._vad_suppress_until:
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
                if self.config.debug_dump_dir is not None:
                    dump_path = await asyncio.get_running_loop().run_in_executor(
                        None, dump_asr_debug_wav, self.config.debug_dump_dir, audio, self.config.sample_rate
                    )
                    logger.info(f"ASR debug wav dumped: {dump_path}")
                logger.info(f"VAD: speech end, {len(audio) / self.config.sample_rate:.2f}s audio, decoding...")
                _decode_t0 = self._monotonic()
                text = await asyncio.get_running_loop().run_in_executor(None, self.asr.decode, audio)
                _decode_cost = self._monotonic() - _decode_t0
                if _decode_cost > 0.5:
                    logger.warning(f"ASR decode took {_decode_cost:.2f}s (PC 侧解码耗时)")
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
                # 重置 gap 基准：decode/unload/publish 属 PC 自身处理耗时（接收循环被
                # 串行 await 阻塞，期间到达的帧排队），不计入下一包的"盒子/网络卡顿"gap；
                # 慢解码由上方 ASR decode took 显式归因。其余路径的 gap 探测面不变。
                self._last_chunk_ts = 0.0
            elif status == "interrupt":
                await self.cancel_tts("wakeup")

    async def unload_asr(self) -> None:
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
                wakeup_source=self.config.wakeup_engine,
            )
        )

    @property
    def bridge_ws(self) -> WebSocket | None:
        return self.bridge.ws

    @bridge_ws.setter
    def bridge_ws(self, value: WebSocket | None) -> None:
        self.bridge.ws = value

    async def play_wakeup_reply(self) -> None:
        """Send the pre-synthesized acknowledgment audio to the EAI_BOX."""
        if self._wakeup_reply is None or self.bridge.ws is None:
            return
        logger.info("wakeup reply task start")
        pcm, sr = self._wakeup_reply
        self._vad_suppress_until = self._monotonic() + len(pcm) / sr + 0.4
        try:
            await self.bridge.send_playback(pcm, sr, self.bridge.next_playback_seq())
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"wakeup reply send failed: {exc}")
            return
        logger.info("wakeup reply sent to bridge")

    def on_playback_done(self, seq: int | None) -> None:
        """bridge 回发 playback_done：按 seq 记账，唤醒等待中的 on_agent_tts。"""
        self.bridge.on_playback_done(seq)
        if seq is not None:
            self._vad_suppress_until = max(self._vad_suppress_until, self._monotonic() + 0.4)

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

    async def send_pcm_to_bridge(self, pcm: np.ndarray, sr: int, seq: int) -> None:
        """把一段播放帧（start + PCM 分片 + end）经 BridgeConnection 发送到 EAI_BOX。"""
        await self.bridge.send_playback(pcm, sr, seq)

    async def on_agent_tts(self, req: TtsRequest) -> TtsResponse:
        # TTS 串行化：连续/并发播报不会交叉 PCM 流，回执按 seq 一一对应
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
            # __file__: 前缀 = 预合成 WAV 直接播放，跳过 Piper 合成（读盘移出事件循环，issue #1056）
            if req.text.startswith("__file__:"):
                pcm, sr = await asyncio.get_running_loop().run_in_executor(
                    None, self._load_wav_file, req.text[len("__file__:") :]
                )
            else:
                pcm, sr = await asyncio.get_running_loop().run_in_executor(None, self.tts.synthesize, req.text)
            duration_s = len(pcm) / sr
            duration_ms = duration_s * 1000
            played = self.bridge_ws is not None
            if played:
                seq = self.bridge.next_playback_seq()
                # 播报期间抑制 VAD，避免麦克风把机器人自己的播报当成命令
                self._vad_suppress_until = self._monotonic() + duration_s + 0.4
                await self.send_pcm_to_bridge(pcm, sr, seq)
                # 等 bridge 真实播完（aplay 退出回执，按 seq 匹配）；超时兜底防旧版 bridge 无回执死等
                if not await self.bridge.wait_playback_done(seq, timeout=duration_s + 5.0):
                    logger.warning(f"playback_done 回执超时 (seq={seq})，按已播完处理")
                else:
                    logger.info(f"TTS playback finished (seq={seq}, duration={duration_s:.2f}s)")
                    # 真实播完后追加抑制窗口，兜底回声尾音（issue #237 bug 2）：
                    # 播放前按 duration 提前算的窗口可能早于实际播完回归；bridge 回执兜底在此显式补齐。
                    self._vad_suppress_until = max(self._vad_suppress_until, self._monotonic() + 0.4)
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
        self.bridge.mark_all_done()
        self._vad_suppress_until = 0.0
        await self.bridge.cancel_playback()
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
        dump_dir / f"loop_dump_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.txt", "a", encoding="utf-8"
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
                logger.debug("pc hb alive")
    finally:
        faulthandler.cancel_dump_traceback_later()
        is_empty = dump_file.tell() == 0
        dump_file.close()
        if is_empty:
            # 从未冻结：不留空文件，避免 data/logs 堆积空 loop_dump_*.txt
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
        _pipeline._bridge_connected_ts = time.monotonic()
        _pipeline._last_chunk_ts = 0.0  # 重连后首个包不算 gap（死窗由 disconnected/connected 记录）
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


def configure_logging(log_dir: Path) -> None:
    """配置 loguru sinks（issue #124）。

    默认 stderr sink 是 DEBUG 级：GUI 把 stderr 重定向到 console 捕获文件后，
    看门狗每 5s 一条的 "pc hb alive" 会淹没该文件。重配为：
    - stderr 只留 WARNING+——console 文件回归崩溃/告警取证本位（faulthandler
      的冻结 dump 走独立文件，不受影响）；
    - INFO+ 写 speech_*.log JSONL——Web 日志查看器的数据源，失败不阻塞服务。
    """
    logger.remove()
    logger.add(sys.stderr, level="WARNING")
    try:
        speech_log = log_dir / f"speech_{datetime.now():%Y%m%d_%H%M%S}.log"
        logger.add(_JsonFileSink(str(speech_log)), level="INFO")
    except Exception as exc:  # noqa: BLE001 - 辅助日志降级
        logger.warning(f"speech 文件日志 sink 启动失败（不影响服务）：{exc}")


def run_pc_service() -> None:
    import uvicorn

    config = SpeechConfig()
    configure_logging(Path("data/logs"))
    # 组合根注入默认日志 sink：语音进程内 get_logger/@logged 汇入同一 loguru 管道
    from embodied_agent.logging_utils import LoguruSink, set_default_sink

    set_default_sink(LoguruSink(logger))
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.pc_host,
        port=config.pc_http_port,
    )


if __name__ == "__main__":
    run_pc_service()
