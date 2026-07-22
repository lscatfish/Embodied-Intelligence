"""Qwen3-ASR engine via sherpa-onnx."""

from __future__ import annotations

from pathlib import Path

import numpy as np

try:
    import sherpa_onnx
except Exception:  # pragma: no cover - optional dependency
    sherpa_onnx = None


class Qwen3ASR:
    """Offline ASR using sherpa-onnx Qwen3-ASR."""

    def __init__(
        self,
        model_dir: str | Path,
        sample_rate: int = 16000,
        feature_dim: int = 128,
        decoding_method: str = "greedy_search",
        num_threads: int = 2,
        provider: str = "cpu",
    ) -> None:
        if sherpa_onnx is None:
            raise RuntimeError("sherpa_onnx is required for Qwen3ASR")
        model_dir = Path(model_dir)
        self.recognizer = sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
            encoder=str(model_dir / "encoder.int8.onnx"),
            decoder=str(model_dir / "decoder.int8.onnx"),
            frontend=str(model_dir / "conv_frontend.onnx"),
            tokens=str(model_dir / "tokenizer" / "tokens.txt"),
            sample_rate=sample_rate,
            feature_dim=feature_dim,
            decoding_method=decoding_method,
            num_threads=num_threads,
            provider=provider,
        )

    def decode(self, waveform: np.ndarray) -> str:
        """Decode a mono float32 waveform sampled at 16 kHz."""
        if waveform.dtype != np.float32:
            waveform = waveform.astype(np.float32)
        if waveform.ndim != 1:
            waveform = waveform.squeeze()
        stream = self.recognizer.create_stream()
        stream.accept_waveform(sample_rate=16000, waveform=waveform)
        self.recognizer.decode_stream(stream)
        return stream.result.text.strip()
