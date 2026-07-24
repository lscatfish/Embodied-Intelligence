"""Azure Speech keyword wake word engine (temporary)."""

from __future__ import annotations

import threading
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


class AzureKeywordWakeWord(WakeWordEngine):
    """Wake word detection using an Azure Speech keyword model (.table).

    Uses continuous keyword recognition (start_keyword_recognition_async):
    the recognizer keeps running after each hit, so no session restart is
    needed on the audio hot path. Restarting a recognize_once session takes
    ~10s inside the SDK when the previous session ended naturally, which
    used to stall the whole pipeline.
    """

    sample_rate: int = 16000
    frame_length: int = 1600  # matches bridge chunk size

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
        self._arm()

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
            try:
                self._recognizer.recognize_once_async(self._model)
                logger.debug("Azure keyword recognition cycle armed")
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

        Events are checked BEFORE writing: once a recognize_once session ends
        the SDK stops consuming the stream, and writing to it blocks when the
        internal buffer fills. Re-arm first so the stream always has a consumer.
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
        with self._lock:
            try:
                self._stream.write(pcm.tobytes())
            except Exception:
                pass
        return -1

    def reset(self) -> None:
        """Re-arm recognition (e.g. after the pipeline processed a command)."""
        self._detected_event.clear()
        self._done_event.clear()
        self._arm_async()

    def __del__(self) -> None:
        with self._lock:
            try:
                if self._recognizer is not None:
                    self._recognizer.stop_recognition_async()
            except Exception:
                pass
            try:
                if self._stream is not None:
                    self._stream.close()
            except Exception:
                pass
            self._stream = None
            self._recognizer = None
