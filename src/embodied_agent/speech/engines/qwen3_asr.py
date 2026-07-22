"""Qwen3-ASR engine via sherpa-onnx, adapted from aubo_dev."""

from __future__ import annotations

from pathlib import Path
import wave

import numpy as np

try:
    import sherpa_onnx
except Exception:  # pragma: no cover - optional dependency
    sherpa_onnx = None


class Qwen3ASR:
    """Local offline ASR backed by sherpa-onnx Qwen3-ASR."""

    def __init__(
        self,
        model_dir: str | Path,
        *,
        num_threads: int = 2,
        provider: str = "cpu",
    ) -> None:
        if sherpa_onnx is None:
            raise RuntimeError("sherpa_onnx is required for Qwen3ASR")
        self._model_path = Path(model_dir)
        self._num_threads = num_threads
        self._provider = provider
        self._recognizer = None

    def init_asr_engine(self) -> bool:
        """Lazy initialization; returns True on success."""
        if sherpa_onnx is None:
            self._recognizer = None
            return False
        try:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
                conv_frontend=str(self._model_path / "conv_frontend.onnx"),
                encoder=str(self._model_path / "encoder.int8.onnx"),
                decoder=str(self._model_path / "decoder.int8.onnx"),
                tokenizer=str(self._model_path / "tokenizer"),
                num_threads=self._num_threads,
                sample_rate=16000,
                feature_dim=128,
                decoding_method="greedy_search",
                provider=self._provider,
            )
        except Exception:
            self._recognizer = None
            return False
        return True

    def decode(self, waveform: np.ndarray) -> str:
        """Decode a mono float32 waveform sampled at 16 kHz.

        Returns the recognized text or an empty string on failure.
        """
        if self._recognizer is None and not self.init_asr_engine():
            return ""
        if waveform.dtype != np.float32:
            waveform = waveform.astype(np.float32)
        if waveform.ndim != 1:
            waveform = waveform.squeeze()
        stream = self._recognizer.create_stream()
        stream.accept_waveform(sample_rate=16000, waveform=waveform)
        self._recognizer.decode_stream(stream)
        return stream.result.text.strip()

    def recognize(self, audio_path: str | Path) -> list[object]:
        """File-based recognition, matching aubo_dev's Qwen3SherpaASR interface.

        Returns [ok: bool, text: str].
        """
        if self._recognizer is None and not self.init_asr_engine():
            return [False, "qwen3_sherpa_asr_not_initialized"]
        try:
            with wave.open(str(audio_path), "rb") as handle:
                if handle.getnchannels() != 1:
                    return [False, "only mono wav is supported"]
                if handle.getsampwidth() != 2:
                    return [False, "only 16-bit wav is supported"]
                sample_rate = handle.getframerate()
                samples = handle.readframes(handle.getnframes())
        except Exception as exc:
            return [False, str(exc)]

        samples_int16 = np.frombuffer(samples, dtype=np.int16)
        samples_float32 = (samples_int16.astype(np.float32) / 32768.0).tolist()
        stream = self._recognizer.create_stream()
        stream.accept_waveform(sample_rate, samples_float32)
        self._recognizer.decode_stream(stream)
        text = stream.result.text.strip()
        return [True, text]
