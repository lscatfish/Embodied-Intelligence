"""
AI 盒子语音模块 — 离线语音识别和播报

功能：
1. 语音唤醒（小具同学）
2. 语音识别（离线 ASR）
3. 语音播报（离线 TTS）
4. 与 PC 端通信

使用：
    from ai_box_voice import AiBoxVoice
    
    voice = AiBoxVoice()
    voice.start_listening()
"""

from __future__ import annotations

import collections
import re
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

import numpy as np

# 项目根目录（aubo_dev 文件夹，含 aubo_app + MODELS）
_SCRIPT_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parent / "aubo_dev"

# 把 aubo_dev 加入 sys.path 以便导入 aubo_app
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


class VoiceController:
    """离线语音控制器：录音 → ASR → 返回文本指令"""

    # 唤醒词别名
    WAKEUP_ALIASES = [
        "小具同学", "小句同学", "小据同学", "小距同学", "小拒同学",
        "小聚同学", "小巨同学", "小矩同学", "小惧同学", "小锯同学",
        "小具", "小句", "小据", "小距", "小拒",
        "小聚", "小巨", "小矩", "小惧", "小锯",
    ]

    # 退出关键词
    EXIT_KEYWORDS = ["退出", "结束", "关闭", "停止", "拜拜", "再见"]

    def __init__(
        self,
        vad_model_path: str | Path | None = None,
        asr_model_dir: str | Path | None = None,
        sample_rate: int = 16000,
        vad_threshold: float = 0.35,
        max_record_seconds: float = 10.0,
        start_timeout: float = 10.0,
    ) -> None:
        """
        初始化语音控制器。

        Args:
            vad_model_path: Silero VAD 模型路径，默认自动查找
            asr_model_dir:  ASR 模型目录，默认自动查找
            sample_rate:    采样率
            vad_threshold:  VAD 触发阈值（0~1，越低越灵敏）
            max_record_seconds: 最长录音秒数
            start_timeout:      开始说话的超时秒数
        """
        # 自动查找模型路径
        resource_dir = _REPO_ROOT / "aubo_app" / "adapters" / "speech" / "resources"
        if vad_model_path is None:
            vad_model_path = resource_dir / "silero_vad.onnx"
        if asr_model_dir is None:
            asr_model_dir = _REPO_ROOT / "MODELS" / "asr"

        self._vad_model_path = Path(vad_model_path)
        self._asr_model_dir = Path(asr_model_dir)
        self._sample_rate = sample_rate
        self._vad_threshold = vad_threshold
        self._max_record_seconds = max_record_seconds
        self._start_timeout = start_timeout

        self._vad = None
        self._asr = None
        self._ready = False
        self._cancel_event = threading.Event()

    def ensure_ready(self) -> bool:
        """加载模型，返回是否成功"""
        if self._ready:
            return True

        # 检查模型文件
        if not self._vad_model_path.exists():
            print(f"❌ VAD 模型缺失: {self._vad_model_path}")
            return False

        asr_required = ["conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx"]
        for f in asr_required:
            if not (self._asr_model_dir / f).exists():
                print(f"❌ ASR 模型缺失: {self._asr_model_dir / f}")
                return False
        if not (self._asr_model_dir / "tokenizer").exists():
            print(f"❌ ASR tokenizer 缺失: {self._asr_model_dir / 'tokenizer'}")
            return False

        # 导入依赖
        try:
            from aubo_app.adapters.speech.vad import VoiceActivityDetection
            from aubo_app.adapters.speech.qwen3_asr import Qwen3SherpaASR
        except ImportError as e:
            print(f"❌ 语音模块导入失败: {e}")
            return False

        # 初始化 VAD
        print("⏳ 加载 VAD 模型...")
        try:
            self._vad = VoiceActivityDetection(self._vad_model_path)
        except Exception as e:
            print(f"❌ VAD 初始化失败: {e}")
            return False

        # 初始化 ASR
        print("⏳ 加载 ASR 模型（Qwen3）...")
        try:
            self._asr = Qwen3SherpaASR(self._asr_model_dir, num_threads=2, provider="cpu")
            if not self._asr.init_asr_engine():
                print("❌ ASR 引擎初始化失败")
                return False
        except Exception as e:
            print(f"❌ ASR 初始化失败: {e}")
            return False

        self._ready = True
        print("✅ 语音模型加载完成")
        return True

    def record_until_silence(self) -> bytes:
        """录音直到静音，返回 PCM 16kHz 16bit mono 字节"""

        try:
            import sounddevice as sd
        except ImportError:
            print("❌ 未安装 sounddevice，请运行: pip install sounddevice")
            return b""

        self._cancel_event.clear()

        chunk_ms = 100
        padding_ms = 400
        chunk_size = int(self._sample_rate * chunk_ms / 1000)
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
            stream = sd.InputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="int16",
                blocksize=chunk_size,
            )
            stream.start()
        except Exception as e:
            print(f"❌ 无法打开麦克风: {e}")
            print("   请检查麦克风是否连接并在系统设置中启用")
            return b""

        print("🎙️  正在录音（说完后自动停止）...")

        try:
            while True:
                elapsed = time.time() - started_at
                if self._cancel_event.is_set():
                    print("⏹️  录音已取消")
                    return b""
                if not triggered and elapsed > self._start_timeout:
                    print("⚠️  未检测到语音，超时")
                    return b""
                if elapsed > self._max_record_seconds:
                    break

                frame, overflowed = stream.read(chunk_size)
                if overflowed:
                    continue
                data = np.asarray(frame, dtype=np.int16).reshape(-1)
                chunk_bytes = data.tobytes()
                float_data = data.astype(np.float32) / 32768.0
                score = self._vad(float_data, sr=self._sample_rate)  # type: ignore
                active = score > self._vad_threshold

                flags[idx] = 1 if active else 0
                idx = (idx + 1) % window_chunks
                flags_end[idx_end] = 1 if active else 0
                idx_end = (idx_end + 1) % window_chunks_end

                if not triggered:
                    ring_buffer.append(chunk_bytes)
                    if idx % 10 == 0:
                        print(f"VAD 实时得分: {score:.3f} {'🔊' if active else '🔇'}", end="\r")
                    if sum(flags) > 0.5 * window_chunks:
                        triggered = True
                        voiced.extend(ring_buffer)
                        ring_buffer.clear()
                        print("\n🔊 检测到语音，继续录音...")
                else:
                    voiced.append(chunk_bytes)
                    ring_buffer.append(chunk_bytes)
                    if (window_chunks_end - sum(flags_end)) > 0.9 * window_chunks_end:
                        print("\n🔇 检测到静音，停止录音")
                        break
        finally:
            stream.stop()
            stream.close()

        if not voiced:
            print("❌ 未捕获到有效音频")
            return b""

        return b"".join(voiced)

    def transcribe(self, audio_bytes: bytes) -> str:
        """将音频字节转为文本"""
        if not audio_bytes:
            return ""

        # 写入临时 WAV
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self._sample_rate)
            wf.writeframes(audio_bytes)

        print("🧠 本地识别中（Qwen3）...")
        try:
            ok, text = self._asr.recognize(tmp_path)  # type: ignore
        finally:
            tmp_path.unlink(missing_ok=True)

        if ok:
            return str(text).strip()
        else:
            print(f"⚠️  ASR 识别失败: {text}")
            return ""

    def listen_for_wakeup(self, timeout: float = 60.0) -> str | None:
        """监听唤醒词"""
        if not self.ensure_ready():
            return None

        started = time.time()

        while time.time() - started < timeout:
            audio = self.record_until_silence()
            if not audio:
                continue
            text = self.transcribe(audio)
            if not text:
                continue
            print(f"听到: {text}")
            text_lower = text.lower()
            for alias in self.WAKEUP_ALIASES:
                if alias.lower() in text_lower:
                    return text
        return None

    def listen_for_command(self, timeout: float = 15.0) -> str | None:
        """监听指令"""
        if not self.ensure_ready():
            return None

        original_max = self._max_record_seconds
        original_start = self._start_timeout
        self._max_record_seconds = 10.0
        self._start_timeout = timeout

        try:
            audio = self.record_until_silence()
            if not audio:
                return None
            return self.transcribe(audio)
        finally:
            self._max_record_seconds = original_max
            self._start_timeout = original_start

    def cancel(self) -> None:
        """取消当前录音"""
        self._cancel_event.set()


class TtsSpeaker:
    """离线 TTS 语音播报器（基于 Piper）"""

    def __init__(self) -> None:
        self._ready = False
        self._backend = None

    def ensure_ready(self) -> bool:
        """加载 TTS 引擎，返回是否成功"""
        if self._ready:
            return True

        try:
            from aubo_app.adapters.speech.tts_backends import (
                TtsBackendConfig,
                build_tts_backend,
                SubprocessAudioPlayer,
            )
        except ImportError as e:
            print(f"⚠️  TTS 模块导入失败: {e}")
            return False

        try:
            config = TtsBackendConfig.from_env(backend="piper")
            self._backend = build_tts_backend(config)
            self._player = SubprocessAudioPlayer()
            self._ready = True
            return True
        except Exception as e:
            print(f"⚠️  TTS 初始化失败: {e}")
            return False

    def speak(self, text: str) -> bool:
        """朗读文本，返回是否成功"""
        if not self.ensure_ready():
            print(f"   (TTS 不可用，跳过播报)")
            return False

        # 限制播报长度（避免太长）
        if len(text) > 500:
            text = text[:500] + "...后面内容已省略"

        try:
            artifact = self._backend.synthesize(text)
            print(f"🔊 正在播报...")
            self._play_audio(artifact.audio_path)
            artifact.audio_path.unlink(missing_ok=True)
            return True
        except Exception as e:
            print(f"⚠️  TTS 播报失败: {e}")
            return False

    @staticmethod
    def _play_audio(audio_path: Path) -> None:
        """跨平台音频播放：优先系统播放器，Windows 回退到 winsound/PowerShell"""
        import platform
        import subprocess

        path_str = str(audio_path)

        # ── Linux / macOS：系统原生播放器 ──
        if platform.system() != "Windows":
            # 优先尝试 SubprocessAudioPlayer 已知的播放器列表
            import shutil
            for player in ["ffplay", "mpv", "aplay", "paplay", "play"]:
                if shutil.which(player):
                    args = [player]
                    if player == "ffplay":
                        args += ["-nodisp", "-autoexit", "-loglevel", "quiet"]
                    elif player == "mpv":
                        args += ["--no-video", "--really-quiet"]
                    elif player == "play":
                        args += ["-q"]
                    args.append(path_str)
                    subprocess.run(args, check=False, timeout=30,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
            raise RuntimeError("未找到音频播放器，请安装 ffmpeg 或 mpv: sudo apt install ffmpeg")

        # ── Windows：先试项目自带的 SubprocessAudioPlayer ──
        try:
            from aubo_app.adapters.speech.tts_backends import SubprocessAudioPlayer
            SubprocessAudioPlayer().play(audio_path)
            return
        except Exception:
            pass

        # ── Windows 回退方案 ──
        # 方案1: winsound（仅 WAV，Python 内置）
        if audio_path.suffix.lower() == ".wav":
            try:
                import winsound
                winsound.PlaySound(path_str, winsound.SND_FILENAME)
                return
            except (ImportError, Exception):
                pass

        # 方案2: PowerShell Media.SoundPlayer
        try:
            subprocess.run(
                ["powershell", "-Command",
                 f'(New-Object System.Media.SoundPlayer "{path_str}").PlaySync()'],
                check=False, timeout=30,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return
        except Exception:
            pass

        # 方案3: PowerShell MediaPlayer（支持 mp3）
        try:
            subprocess.run(
                ["powershell", "-Command",
                 f'Add-Type -AssemblyName PresentationCore; '
                 f'$player = New-Object System.Windows.Media.MediaPlayer; '
                 f'$player.Open("{path_str}"); $player.Play(); '
                 f'Start-Sleep -Seconds 2'],
                check=False, timeout=30,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception:
            raise RuntimeError("Windows 上未找到可用音频播放器，请安装 ffmpeg")


class AiBoxVoice:
    """AI 盒子语音交互主类"""

    def __init__(self, on_command: Callable[[str], None] | None = None):
        """
        初始化 AI 盒子语音模块
        
        Args:
            on_command: 接收到语音指令时的回调函数
        """
        self.voice_ctrl = VoiceController()
        self.tts = TtsSpeaker()
        self.on_command = on_command
        self.running = False
        self.woken_up = False

    def initialize(self) -> bool:
        """初始化语音模块"""
        print("🎤 初始化 AI 盒子语音模块...")
        
        if not self.voice_ctrl.ensure_ready():
            print("❌ 语音识别初始化失败")
            return False
            
        if not self.tts.ensure_ready():
            print("❌ 语音播报初始化失败")
            return False
            
        print("✅ AI 盒子语音模块初始化完成")
        return True

    def start_listening(self) -> None:
        """开始语音监听主循环"""
        if not self.initialize():
            return

        self.running = True
        print("🎧 开始语音监听...")
        print("请说「小具同学」唤醒")

        while self.running:
            try:
                if not self.woken_up:
                    # 等待唤醒词
                    wakeup_text = self.voice_ctrl.listen_for_wakeup()
                    if wakeup_text is None:
                        continue
                        
                    if any(kw in wakeup_text for kw in self.voice_ctrl.EXIT_KEYWORDS):
                        print("收到退出指令")
                        self.tts.speak("已退出，再见")
                        self.running = False
                        break
                        
                    print("检测到唤醒词!")
                    self.tts.speak("我已就绪，请下达指令")
                    self.woken_up = True

                # 听取指令
                print("请下达指令...")
                instruction = self.voice_ctrl.listen_for_command()
                if instruction is None:
                    continue

                if any(kw in instruction for kw in self.voice_ctrl.EXIT_KEYWORDS):
                    print("收到退出指令")
                    self.tts.speak("已退出，再见")
                    self.running = False
                    break

                print(f"识别指令: {instruction}")
                
                # 调用回调函数处理指令
                if self.on_command:
                    self.on_command(instruction)

            except Exception as e:
                print(f"语音循环错误: {e}")
                time.sleep(1)

    def stop(self) -> None:
        """停止语音监听"""
        self.running = False
        self.voice_ctrl.cancel()

    def speak(self, text: str) -> None:
        """播报文本"""
        self.tts.speak(text)


# ─── 测试代码 ─────────────────────────────────────────────

if __name__ == "__main__":
    def test_command(cmd: str):
        print(f"收到指令: {cmd}")
        # 这里可以添加指令处理逻辑
    
    voice = AiBoxVoice(on_command=test_command)
    try:
        voice.start_listening()
    except KeyboardInterrupt:
        print("\n停止语音监听")
        voice.stop()