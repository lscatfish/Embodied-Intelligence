# SPDX-License-Identifier: Apache-2.0
"""Azure Speech 关键词唤醒引擎（当前默认引擎，SpeechConfig.wakeup_engine 默认 "azure"）。"""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from loguru import logger

from embodied_agent.speech.engines.base import WakeWordEngine

try:
    import azure.cognitiveservices.speech as speechsdk
    from azure.cognitiveservices.speech.audio import AudioConfig, PushAudioInputStream
except Exception:  # pragma: no cover - optional dependency
    speechsdk = None
    PushAudioInputStream = None
    AudioConfig = None

# 喂流队列上限（100ms/块 → 2 秒音频）：满则丢最旧
# —— 唤醒场景陈旧音频无价值，队列只用于隔离 write 阻塞
_FEED_QUEUE_MAX = 20


class AzureKeywordWakeWord(WakeWordEngine):
    """Wake word detection using an Azure Speech keyword model (.table).

    Uses continuous keyword recognition (start_keyword_recognition_async):
    the recognizer keeps running after each hit, so no session restart is
    needed on the audio hot path. Restarting a recognize_once session takes
    ~10s inside the SDK when the previous session ended naturally, which
    used to stall the whole pipeline.

    喂流模型（2026-07-25 重构，116s 黑洞修复）：
    SDK 识别会话结束（唤醒命中/取消）时会停止消费流，此刻 ``stream.write()``
    阻塞到重建会话恢复消费（实测偶发 87~116s，阻塞期间音频管道全瘫、
    EAI_BOX 看门狗重启）。因此 ``process()`` 不再直接写流——PCM 投入有界
    队列（满丢最旧），专职 feeder 线程执行 ``write()``：阻塞只堵 feeder 自己。
    实测阻塞期间不持 GIL（其他线程日志正常），音频管道从此与此类阻塞无关。
    """

    sample_rate: int = 16000
    frame_length: int = 1600  # matches bridge chunk size

    @property
    def queue_size(self) -> int:
        """喂流队列当前积压块数（只读观测；喂流永不阻塞，满则丢最旧）。"""
        return self._feed_queue.qsize()

    def __init__(self, keyword_model_path: str | Path) -> None:
        if speechsdk is None:
            raise RuntimeError("azure-cognitiveservices-speech is required for AzureKeywordWakeWord")
        self._keyword_model_path = Path(keyword_model_path)
        if not self._keyword_model_path.exists():
            raise FileNotFoundError(f"keyword model not found: {self._keyword_model_path}")
        self._speechsdk: Any = speechsdk
        self._model = speechsdk.KeywordRecognitionModel(str(self._keyword_model_path))
        self._detected_event = threading.Event()
        self._done_event = threading.Event()
        self._lock = threading.Lock()
        self._stream: Any = PushAudioInputStream()
        audio_config = AudioConfig(stream=self._stream)
        # Python SDK 的 KeywordRecognizer 没有连续识别 API，只能 recognize_once；
        # 但重建识别器/关闭流会在 SDK 内部阻塞 ~10s，因此识别器和流常驻，
        # 每个周期只在同一个识别器上重新武装 recognize_once_async。
        self._recognizer: Any = speechsdk.KeywordRecognizer(audio_config)
        self._recognizer.recognized.connect(self._on_recognized)
        self._recognizer.canceled.connect(self._on_canceled)
        self._arming = False
        # 有界喂流队列 + 专职 feeder 线程（见类 docstring）
        self._feed_queue: queue.Queue[bytes] = queue.Queue(maxsize=_FEED_QUEUE_MAX)
        self._feeder_stop = threading.Event()
        self._feeder = threading.Thread(target=self._feed_loop, daemon=True, name="azure-wake-feeder")
        self._feeder.start()
        self._arm()

    def _feed_loop(self) -> None:
        """专职喂流线程：队列 → stream.write。write 阻塞只影响本线程。"""
        while not self._feeder_stop.is_set():
            try:
                data = self._feed_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            with self._lock:
                stream = self._stream
                if stream is None:
                    return
                try:
                    stream.write(data)
                except Exception:  # noqa: BLE001 - 流状态异常降级，等下一块
                    pass

    def _arm(self) -> None:
        """Start a new recognize_once cycle (synchronous, used at init)."""
        self._detected_event.clear()
        self._done_event.clear()
        self._recognizer.recognize_once_async(self._model)
        logger.debug("Azure keyword recognition cycle armed")

    def _arm_async(self) -> None:
        """Re-arm in a background thread so a slow SDK teardown (~10s observed
        in production after a session ends) never stalls the audio pipeline."""
        if self._arming:
            return
        self._arming = True

        def _do() -> None:
            t0 = time.monotonic()
            logger.info("Azure keyword re-arm begin")
            try:
                self._recognizer.recognize_once_async(self._model)
                cost = time.monotonic() - t0
                logger.info(f"Azure keyword re-arm end (cost {cost:.2f}s)")
            except Exception as exc:
                logger.warning(f"failed to re-arm keyword recognition: {exc}")
            finally:
                self._arming = False

        threading.Thread(target=_do, daemon=True).start()

    def _on_recognized(self, evt: Any) -> None:
        result = getattr(evt, "result", None)
        if result is not None and result.reason == self._speechsdk.ResultReason.RecognizedKeyword:
            logger.info("Azure keyword recognized")
            self._detected_event.set()
        self._done_event.set()

    def _on_canceled(self, evt: Any) -> None:
        logger.debug(f"Azure keyword recognition canceled: {getattr(evt, 'reason', evt)}")
        self._done_event.set()

    def process(self, pcm: np.ndarray) -> int:
        """Feed one audio chunk. Returns keyword index (0) if detected, else -1.

        永不阻塞：命中/会话结束只做事件处理与 re-arm；PCM 投有界队列
        （满丢最旧），写流由 feeder 线程承担——write 阻塞不再传导到音频管道。
        """
        if pcm.dtype != np.int16:
            pcm = pcm.astype(np.int16)
        # 回调里先 set detected 再 set done，因此先查 detected 即可避免竞态
        if self._detected_event.is_set():
            self._detected_event.clear()
            self._done_event.clear()
            self._arm_async()
            return 0
        if self._done_event.is_set():
            self._done_event.clear()
            self._arm_async()
        data = pcm.tobytes()
        try:
            self._feed_queue.put_nowait(data)
        except queue.Full:
            try:
                self._feed_queue.get_nowait()  # 丢最旧
            except queue.Empty:
                pass
            try:
                self._feed_queue.put_nowait(data)
            except queue.Full:
                pass
        return -1

    def reset(self) -> None:
        """Re-arm recognition (e.g. after the pipeline processed a command)."""
        self._detected_event.clear()
        self._done_event.clear()
        self._arm_async()

    def close(self) -> None:
        """生命周期收尾（幂等）：停 feeder 线程、停识别器、关输入流。

        收编原 __del__ 的直写收尾，供测试/宿主在生命周期终点显式调用。
        feeder 若正阻塞在 stream.write（SDK 会话结束实测 87~116s）会占用
        self._lock，此时不等待该锁（acquire 超时即放弃）——被废弃对象的
        写阻塞不影响进程/测试收尾。
        """
        self._feeder_stop.set()
        acquired = self._lock.acquire(timeout=0.5)
        if acquired:
            try:
                recognizer = self._recognizer
                stream = self._stream
                self._recognizer = None
                self._stream = None
            finally:
                self._lock.release()
        else:
            recognizer = self._recognizer
            stream = self._stream
            self._recognizer = None
            self._stream = None
        if recognizer is not None:
            try:
                recognizer.stop_recognition_async()
            except Exception:  # noqa: BLE001
                pass
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass
