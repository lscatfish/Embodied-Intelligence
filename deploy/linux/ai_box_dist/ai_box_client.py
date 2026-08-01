"""AI 盒子分布式客户端主程序。

职责：
1. 语音唤醒 + ASR + TTS（本地离线推理）
2. TCP Socket 连接 PC 主控
3. 唤醒/识别结果发送给 PC，接收 PC 的播报指令并播放
4. 心跳保活 + 断线重连

工作流程：
1. 连接 PC（失败则指数退避重连）
2. 等待唤醒词 → 发送 wakeup_detected → 播放应答
3. 录音 → ASR → 发送 voice_command
4. 等待 PC 的 speak_text/speak_file → TTS 播报 → 发送 tts_finished
5. 循环 2-4
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path

from config import AiBoxConfig
from protocol import (
    DecodeError,
    Message,
    MessageType,
    create_heartbeat,
    create_tts_finished,
    create_voice_command,
    create_wakeup_detected,
    decode_message,
    encode_message,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
_log = logging.getLogger("ai_box")

# 语音模块延迟导入（需要 aubo_app + MODELS）
_voice_ctrl = None
_tts_speaker = None


def _init_voice(config: AiBoxConfig) -> bool:
    """初始化语音模块（VAD + ASR + TTS）。"""
    global _voice_ctrl, _tts_speaker

    if _voice_ctrl is not None and _tts_speaker is not None:
        return True

    # 查找 aubo_app 模块：按优先级搜索候选目录
    home = Path.home()
    candidates = [
        home / "aubo_dev",                     # ~/aubo_dev（盒子默认路径）
        Path(__file__).resolve().parent.parent,  # ai_box_dist 的父目录
        Path(__file__).resolve().parent.parent / "aubo_dev",  # ../aubo_dev
    ]
    repo_root = None
    for cand in candidates:
        if (cand / "aubo_app" / "adapters" / "speech" / "vad.py").exists():
            repo_root = cand
            break
    if repo_root is None:
        _log.error("未找到 aubo_app 语音模块（已搜索: %s）", ", ".join(str(c) for c in candidates))
        return False
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    _log.info("aubo_app 模块目录: %s", repo_root)

    try:
        from aubo_app.adapters.speech.vad import VoiceActivityDetection
        from aubo_app.adapters.speech.qwen3_asr import Qwen3SherpaASR
    except ImportError as e:
        _log.error("语音模块导入失败（需要 aubo_app）: %s", e)
        return False

    # VAD 模型
    vad_path = Path(config.vad_model_path)
    if not vad_path.is_absolute():
        vad_path = repo_root / config.vad_model_path
    if not vad_path.exists():
        # 回退到 aubo_app/resources 下
        vad_path = repo_root / "aubo_app" / "adapters" / "speech" / "resources" / "silero_vad.onnx"
    if not vad_path.exists():
        _log.error("VAD 模型缺失: %s", vad_path)
        return False

    # ASR 模型目录
    asr_dir = Path(config.asr_model_dir)
    if not asr_dir.is_absolute():
        asr_dir = repo_root / asr_dir
    if not asr_dir.exists():
        _log.error("ASR 模型目录缺失: %s", asr_dir)
        return False

    _log.info("VAD 模型: %s", vad_path)
    _log.info("ASR 模型: %s", asr_dir)

    _log.info("加载 VAD 模型...")
    try:
        _voice_ctrl = VoiceActivityDetection(vad_path)
    except Exception as e:
        _log.error("VAD 初始化失败: %s", e)
        return False

    _log.info("加载 ASR 模型（Qwen3）...")
    try:
        _asr = Qwen3SherpaASR(asr_dir, num_threads=2, provider="cpu")
        if not _asr.init_asr_engine():
            _log.error("ASR 引擎初始化失败")
            return False
        _voice_ctrl._asr = _asr  # VAD 和 ASR 组合使用
    except Exception as e:
        _log.error("ASR 初始化失败: %s", e)
        return False

    try:
        from aubo_app.adapters.speech.tts_backends import (
            TtsBackendConfig,
            SubprocessAudioPlayer,
            build_tts_backend,
        )

        tts_config = TtsBackendConfig.from_env(backend=config.tts_backend)
        _tts_speaker = _TtsWrapper(
            build_tts_backend(tts_config),
            SubprocessAudioPlayer(),
            Path(config.speech_assets_dir),
        )
    except Exception as e:
        _log.error("TTS 初始化失败: %s", e)
        return False

    _log.info("语音模块初始化完成")
    return True


class _TtsWrapper:
    """TTS 播报封装：支持文本合成和预合成文件播放。"""

    def __init__(self, backend, player, assets_dir: Path):
        self._backend = backend
        self._player = player
        self._assets_dir = assets_dir

    def speak_text(self, text: str) -> None:
        if len(text) > 500:
            text = text[:500] + "..."
        try:
            artifact = self._backend.synthesize(text)
            self._player.play(artifact.audio_path)
            artifact.audio_path.unlink(missing_ok=True)
        except Exception as e:
            _log.error("TTS 播报失败: %s", e)

    def speak_file(self, wav_path: str) -> None:
        path = Path(wav_path)
        if not path.is_absolute():
            path = self._assets_dir / wav_path
        if not path.exists():
            _log.warning("语音文件不存在: %s", path)
            return
        try:
            self._player.play(path)
        except Exception as e:
            _log.error("文件播放失败: %s", e)


class AiBoxClient:
    """AI 盒子分布式客户端。"""

    WAKEUP_ALIASES = [
        "小具同学", "小句同学", "小据同学", "小距同学", "小拒同学",
        "小聚同学", "小巨同学", "小矩同学", "小惧同学", "小锯同学",
        "小具", "小句", "小据", "小距", "小拒",
        "小聚", "小巨", "小矩", "小惧", "小锯",
    ]
    EXIT_KEYWORDS = ["退出", "结束", "关闭", "停止", "拜拜", "再见"]

    def __init__(self, config: AiBoxConfig):
        self._config = config
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._connected = False
        self._stop_event = asyncio.Event()
        self._write_lock = asyncio.Lock()
        self._processing_task = False

    async def run(self) -> None:
        """主循环：连接 PC → 语音交互。"""
        if not _init_voice(self._config):
            _log.error("语音模块初始化失败，退出")
            return

        while not self._stop_event.is_set():
            if not await self._connect():
                await asyncio.sleep(self._config.reconnect_interval_s)
                continue

            # 连接成功，启动心跳和消息接收
            heartbeat_task = asyncio.create_task(self._heartbeat_loop())
            try:
                await self._voice_interaction_loop()
            except Exception:
                _log.exception("语音交互循环异常")
            finally:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
                await self._disconnect()

    async def _connect(self) -> bool:
        """连接 PC 主控。"""
        try:
            self._reader, self._writer = await asyncio.open_connection(
                self._config.pc_host, self._config.pc_port
            )
            self._connected = True
            _log.info("已连接 PC: %s:%d", self._config.pc_host, self._config.pc_port)
            return True
        except OSError as e:
            _log.warning("连接 PC 失败: %s（%ds 后重试）", e, int(self._config.reconnect_interval_s))
            return False

    async def _disconnect(self) -> None:
        self._connected = False
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        self._writer = None
        self._reader = None

    async def _heartbeat_loop(self) -> None:
        """定期发送心跳。"""
        while self._connected and not self._stop_event.is_set():
            await asyncio.sleep(self._config.heartbeat_interval_s)
            await self._send(create_heartbeat())

    async def _voice_interaction_loop(self) -> None:
        """语音交互主循环（与 backup_plans/ai_box_real.py 逻辑一致）。"""
        # 启动消息接收协程
        recv_task = asyncio.create_task(self._receive_loop())

        woken_up = False
        try:
            while self._connected and not self._stop_event.is_set():
                if self._processing_task:
                    await asyncio.sleep(0.1)
                    continue

                if not woken_up:
                    # 等待唤醒词
                    wakeup_text = await self._listen_for_wakeup()
                    if wakeup_text is None:
                        continue
                    if any(kw in wakeup_text for kw in self.EXIT_KEYWORDS):
                        _log.info("收到退出指令")
                        self._tts_speak("已退出，再见")
                        self._stop_event.set()
                        break
                    _log.info("检测到唤醒词！")
                    await self._send(create_wakeup_detected("小具同学"))
                    self._tts_speak("我已就绪，请下达指令")
                    woken_up = True

                # 听取指令
                instruction = await self._listen_for_command()
                if instruction is None:
                    continue
                if any(kw in instruction for kw in self.EXIT_KEYWORDS):
                    _log.info("收到退出指令")
                    self._tts_speak("已退出，再见")
                    self._stop_event.set()
                    break

                _log.info("识别指令: %s", instruction)
                await self._send(create_voice_command(instruction))
                self._processing_task = True
                # 等待 PC 回复（speak_text/task_result），由 _receive_loop 处理
        finally:
            recv_task.cancel()
            try:
                await recv_task
            except asyncio.CancelledError:
                pass

    async def _receive_loop(self) -> None:
        """接收 PC 消息。"""
        while self._connected and not self._stop_event.is_set():
            try:
                line = await self._reader.readline()
            except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
                break
            if not line:
                break
            try:
                msg = decode_message(line)
            except DecodeError as e:
                _log.warning("消息解码失败: %s", e)
                continue
            await self._handle_pc_message(msg)

    async def _handle_pc_message(self, msg: Message) -> None:
        """处理 PC 消息。"""
        if msg.msg_type == MessageType.SPEAK_TEXT:
            text = msg.data.get("text", "")
            req_id = msg.data.get("request_id", "")
            _log.info("收到播报文本: %s", text[:50])
            await asyncio.to_thread(_tts_speaker.speak_text, text)
            await self._send(create_tts_finished(req_id))
            self._processing_task = False

        elif msg.msg_type == MessageType.SPEAK_FILE:
            wav_path = msg.data.get("wav_path", "")
            req_id = msg.data.get("request_id", "")
            _log.info("收到语音文件: %s", wav_path)
            await asyncio.to_thread(_tts_speaker.speak_file, wav_path)
            await self._send(create_tts_finished(req_id))
            self._processing_task = False

        elif msg.msg_type == MessageType.TASK_RESULT:
            tts_text = msg.data.get("tts_text", "")
            req_id = msg.data.get("request_id", "")
            if tts_text:
                _log.info("收到任务结果: %s", tts_text[:50])
                await asyncio.to_thread(_tts_speaker.speak_text, tts_text)
            await self._send(create_tts_finished(req_id))
            self._processing_task = False

        elif msg.msg_type == MessageType.SYSTEM_STATUS:
            _log.info("系统状态: %s", msg.data)

    async def _listen_for_wakeup(self) -> str | None:
        """监听唤醒词（在线程中执行阻塞录音）。"""
        audio = await asyncio.to_thread(self._record_until_silence, self._config.wakeup_timeout_s)
        if not audio:
            return None
        text = await asyncio.to_thread(self._transcribe, audio)
        if not text:
            return None
        _log.info("听到: %s", text)
        text_lower = text.lower()
        for alias in self.WAKEUP_ALIASES:
            if alias.lower() in text_lower:
                return text
        return None

    async def _listen_for_command(self) -> str | None:
        """监听指令。"""
        audio = await asyncio.to_thread(self._record_until_silence, self._config.asr_start_timeout_s)
        if not audio:
            return None
        return await asyncio.to_thread(self._transcribe, audio)

    def _record_until_silence(self, timeout: float) -> bytes:
        """录音直到静音（阻塞，在 to_thread 中调用）。"""
        import collections
        import wave
        import tempfile

        import numpy as np
        import sounddevice as sd

        sr = self._config.sample_rate
        chunk_ms = 100
        padding_ms = 400
        chunk_size = int(sr * chunk_ms / 1000)
        window_chunks = int(padding_ms / chunk_ms)
        window_chunks_end = window_chunks * 2

        ring_buffer = collections.deque(maxlen=window_chunks)
        flags = [0] * window_chunks
        flags_end = [0] * window_chunks_end
        idx = idx_end = 0
        voiced: list[bytes] = []
        triggered = False
        started_at = time.time()

        try:
            stream = sd.InputStream(samplerate=sr, channels=1, dtype="int16", blocksize=chunk_size)
            stream.start()
        except Exception as e:
            _log.error("无法打开麦克风: %s", e)
            return b""

        try:
            while True:
                elapsed = time.time() - started_at
                if not triggered and elapsed > timeout:
                    return b""
                if elapsed > self._config.asr_max_record_seconds:
                    break

                frame, _ = stream.read(chunk_size)
                data = np.asarray(frame, dtype=np.int16).reshape(-1)
                chunk_bytes = data.tobytes()
                float_data = data.astype(np.float32) / 32768.0
                score = _voice_ctrl(float_data, sr=sr)
                active = score > self._config.vad_threshold

                flags[idx] = 1 if active else 0
                idx = (idx + 1) % window_chunks
                flags_end[idx_end] = 1 if active else 0
                idx_end = (idx_end + 1) % window_chunks_end

                if not triggered:
                    ring_buffer.append(chunk_bytes)
                    if sum(flags) > 0.5 * window_chunks:
                        triggered = True
                        voiced.extend(ring_buffer)
                        ring_buffer.clear()
                else:
                    voiced.append(chunk_bytes)
                    ring_buffer.append(chunk_bytes)
                    if (window_chunks_end - sum(flags_end)) > 0.9 * window_chunks_end:
                        break
        finally:
            stream.stop()
            stream.close()

        return b"".join(voiced) if voiced else b""

    def _transcribe(self, audio_bytes: bytes) -> str:
        """ASR 识别（阻塞，在 to_thread 中调用）。"""
        if not audio_bytes:
            return ""
        import tempfile
        import wave
        from pathlib import Path

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self._config.sample_rate)
            wf.writeframes(audio_bytes)

        try:
            ok, text = _voice_ctrl._asr.recognize(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

        return str(text).strip() if ok else ""

    def _tts_speak(self, text: str) -> None:
        """TTS 播报（阻塞，需在 to_thread 中调用）。"""
        if _tts_speaker:
            _tts_speaker.speak_text(text)

    async def _send(self, msg: Message) -> None:
        """发送消息给 PC。"""
        if not self._connected or self._writer is None:
            return
        data = encode_message(msg)
        try:
            async with self._write_lock:
                self._writer.write(data)
                await self._writer.drain()
        except (ConnectionResetError, BrokenPipeError, OSError) as e:
            _log.warning("发送消息失败: %s", e)
            self._connected = False


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="AI 盒子分布式客户端")
    parser.add_argument("--pc-host", default=None, help="PC 主控 IP（覆盖 .env）")
    parser.add_argument("--pc-port", type=int, default=None, help="PC 主控端口（覆盖 .env）")
    args = parser.parse_args()

    config = AiBoxConfig()
    if args.pc_host:
        config.pc_host = args.pc_host
    if args.pc_port:
        config.pc_port = args.pc_port

    client = AiBoxClient(config)
    try:
        asyncio.run(client.run())
    except KeyboardInterrupt:
        _log.info("AI 盒子客户端停止")


if __name__ == "__main__":
    main()
