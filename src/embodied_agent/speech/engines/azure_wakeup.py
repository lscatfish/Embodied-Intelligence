"""Azure Speech keyword wake word engine (temporary)."""

from __future__ import annotations

from pathlib import Path
import threading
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
    """Wake word detection using an Azure Speech keyword model (.table)."""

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
        self._stream: Any | None = None
        self._recognizer: Any | None = None
        self._detected_event = threading.Event()
        self._done_event = threading.Event()
        self._lock = threading.Lock()
        self._start_recognition()

    def _start_recognition(self) -> None:
        with self._lock:
            self._detected_event.clear()
            self._done_event.clear()
            if self._stream is not None:
                try:
                    self._stream.close()
                except Exception:
                    pass
            self._stream = PushAudioInputStream()
            audio_config = AudioConfig(stream=self._stream)
            self._recognizer = self._speechsdk.KeywordRecognizer(audio_config)
            self._recognizer.recognized.connect(self._on_recognized)
            self._recognizer.canceled.connect(self._on_canceled)
            self._recognizer.recognize_once_async(self._model)
            logger.debug("Azure keyword recognition cycle started")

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

        Events are checked BEFORE writing: after a recognize_once session ends
        (detected or canceled) the SDK stops consuming the stream, and writing
        to the dead stream blocks once its internal buffer (~10s of audio) is
        full. Restart the session first so we never write into a dead stream.
        """
        if pcm.dtype != np.int16:
            pcm = pcm.astype(np.int16)
        if self._detected_event.is_set():
            self._start_recognition()
            return 0
        if self._done_event.is_set():
            self._start_recognition()
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.write(pcm.tobytes())
                except Exception:
                    pass
        return -1

    def reset(self) -> None:
        """Restart keyword recognition."""
        self._start_recognition()

    def __del__(self) -> None:
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            self._recognizer = None
