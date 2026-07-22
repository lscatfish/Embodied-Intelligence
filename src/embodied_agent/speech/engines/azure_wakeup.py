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
        self._lock = threading.Lock()
        self._stream: Any = PushAudioInputStream()
        audio_config = AudioConfig(stream=self._stream)
        self._recognizer: Any = speechsdk.KeywordRecognizer(audio_config)
        self._recognizer.recognized.connect(self._on_recognized)
        self._recognizer.canceled.connect(self._on_canceled)
        self._recognizer.start_keyword_recognition_async(self._model)
        logger.debug("Azure continuous keyword recognition started")

    def _on_recognized(self, evt: Any) -> None:
        result = getattr(evt, "result", None)
        if result is not None and result.reason == self._speechsdk.ResultReason.RecognizedKeyword:
            logger.info("Azure keyword recognized")
            self._detected_event.set()

    def _on_canceled(self, evt: Any) -> None:
        logger.warning(f"Azure keyword recognition canceled: {getattr(evt, 'reason', evt)}")

    def process(self, pcm: np.ndarray) -> int:
        """Feed one audio chunk. Returns keyword index (0) if detected, else -1."""
        if pcm.dtype != np.int16:
            pcm = pcm.astype(np.int16)
        with self._lock:
            try:
                self._stream.write(pcm.tobytes())
            except Exception:
                pass
        if self._detected_event.is_set():
            self._detected_event.clear()
            return 0
        return -1

    def reset(self) -> None:
        """Clear any pending detection (recognition itself is continuous)."""
        self._detected_event.clear()

    def __del__(self) -> None:
        with self._lock:
            try:
                if self._recognizer is not None:
                    self._recognizer.stop_keyword_recognition_async()
            except Exception:
                pass
            try:
                if self._stream is not None:
                    self._stream.close()
            except Exception:
                pass
            self._stream = None
            self._recognizer = None
