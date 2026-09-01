# SPDX-License-Identifier: Apache-2.0
"""Qwen3-ASR engine via sherpa-onnx, adapted from aubo_dev."""

from __future__ import annotations

import ctypes
import gc
import os
import wave
from pathlib import Path

import numpy as np
from loguru import logger

# cuDNN 9 split libraries, leaf dependencies first.
_CUDNN_LOAD_ORDER = (
    "cudnn_heuristic64_9.dll",
    "cudnn_ops64_9.dll",
    "cudnn_adv64_9.dll",
    "cudnn_cnn64_9.dll",
    "cudnn_graph64_9.dll",
    "cudnn_engines_precompiled64_9.dll",
    "cudnn_engines_runtime_compiled64_9.dll",
    "cudnn64_9.dll",
)


def _cudnn_bin_dirs() -> list[Path]:
    """Locate cuDNN bin dirs (env var first, then standard NVIDIA layout)."""
    dirs: list[Path] = []
    base = os.environ.get("CUDNN_PATH")
    if base:
        dirs.append(Path(base) / "bin")
    prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    dirs.extend(sorted((prog / "NVIDIA" / "CUDNN").glob("v*/bin/*/x64")))
    return [d for d in dirs if d.is_dir()]


def _register_cuda_dll_dirs() -> None:
    """Make CUDA Toolkit / cuDNN DLLs resolvable for ORT's CUDA provider.

    onnxruntime-gpu loads ``onnxruntime_providers_cuda.dll`` lazily through
    its own LoadLibrary call, whose dependencies (cudart/cublas/cudnn) do
    not honour ``os.add_dll_directory``. Preloading the cuDNN split
    libraries by full path lets the loader reuse the already-loaded modules
    by name. CUDA Toolkit bin (cudart/cublas) is usually on PATH already;
    it is registered here as a fallback.
    """
    if os.name != "nt":
        return
    cuda_path = os.environ.get("CUDA_PATH")
    candidates = [Path(cuda_path) / "bin"] if cuda_path else []
    prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    candidates.extend(sorted((prog / "NVIDIA GPU Computing Toolkit" / "CUDA").glob("v*/bin")))
    candidates.extend(_cudnn_bin_dirs())
    for directory in candidates:
        try:
            os.add_dll_directory(str(directory))
        except OSError:
            pass
    cudnn_dirs = _cudnn_bin_dirs()
    if cudnn_dirs:
        for name in _CUDNN_LOAD_ORDER:
            dll = cudnn_dirs[0] / name
            if dll.exists():
                try:
                    ctypes.WinDLL(str(dll))
                except OSError:
                    pass


def _preload_onnxruntime() -> None:
    """Preload the onnxruntime.dll shipped with the onnxruntime package.

    Windows 11 ships a Windows ML ``onnxruntime.dll`` (ORT 1.17.x) in
    ``C:\\Windows\\System32``. sherpa-onnx 1.13 is compiled against newer
    ORT headers, and its ``_sherpa_onnx.pyd`` sits in a directory without its
    own onnxruntime.dll, so the Windows loader resolves the dependency to
    System32 and the API version negotiation fails with a segfault:

        The requested API version [27] is not available, only API versions
        [1, 17] are supported in this build. Current ORT Version is: 1.17.1

    Loading the venv's onnxruntime.dll into the process first makes the
    loader reuse the already-loaded module instead. No-op when the file does
    not exist (Linux/macOS rely on their own resolution).
    """
    _register_cuda_dll_dirs()
    try:
        import onnxruntime
    except Exception:
        return
    capi = Path(onnxruntime.__file__).resolve().parent / "capi"
    for name in ("onnxruntime.dll", "onnxruntime_providers_shared.dll"):
        dll = capi / name
        if dll.exists():
            try:
                ctypes.WinDLL(str(dll))
            except OSError:
                pass


_preload_onnxruntime()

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
        except Exception as exc:
            self._recognizer = None
            logger.warning(f"Qwen3ASR init failed: {exc}")
            return False
        return True

    @property
    def is_loaded(self) -> bool:
        """识别器是否已加载（只读快照；初始化失败/卸载后为 False，供服务层区分「引擎失败」与「正常空识别」）。"""
        return self._recognizer is not None

    def unload(self) -> None:
        """Destroy the recognizer and release its GPU memory.

        onnxruntime's CUDA arena never returns memory to the driver while the
        sessions are alive; tearing the recognizer down is the only in-process
        way to give the memory back. decode() re-initializes lazily on next
        use (~4s one-time cost).
        """
        self._recognizer = None
        gc.collect()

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
