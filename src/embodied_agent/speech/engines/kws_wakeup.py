"""sherpa-onnx KWS 唤醒引擎：中文关键词检测（WenetSpeech zipformer，拼音建模）。

接口与 WakeWordEngine 完全一致；纯 CPU 流式推理，无会话/流模型阻塞问题。
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

import numpy as np
from loguru import logger

from .base import WakeWordEngine


def _preload_onnxruntime() -> None:
    r"""Windows 11 自带 System32\onnxruntime.dll (1.17.x)，sherpa-onnx 的 pyd 会误加载它，
    导致 API 版本协商失败（同 qwen3_asr 既有注释）。先把 venv 内的 onnxruntime.dll
    预加载进进程，让加载器复用已加载模块。"""
    if os.name != "nt":
        return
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
except Exception:  # pragma: no cover - 可选依赖
    sherpa_onnx = None

_ENCODER = "encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
_DECODER = "decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
_JOINER = "joiner-epoch-12-avg-2-chunk-16-left-64.onnx"


class KwsWakeWord(WakeWordEngine):
    """sherpa-onnx KeywordSpotter 中文唤醒词检测（流式，纯 CPU）。"""

    sample_rate: int = 16000
    frame_length: int = 1600

    def __init__(
        self,
        model_dir: str | Path,
        keywords_file: str | Path,
        threshold: float = 0.4,
        num_threads: int = 2,
        cooldown_chunks: int = 20,
    ) -> None:
        if sherpa_onnx is None:
            raise RuntimeError("sherpa_onnx is required for KwsWakeWord")
        model_dir = Path(model_dir)
        keywords_file = Path(keywords_file)
        for name in (_ENCODER, _DECODER, _JOINER, "tokens.txt"):
            if not (model_dir / name).exists():
                raise FileNotFoundError(f"KWS model file missing: {model_dir / name}")
        if not keywords_file.exists():
            raise FileNotFoundError(f"KWS keywords file missing: {keywords_file}")

        self._threshold = threshold
        self._cooldown_chunks = cooldown_chunks
        self._cooldown_remaining = 0
        self._spotter = sherpa_onnx.KeywordSpotter(
            tokens=str(model_dir / "tokens.txt"),
            encoder=str(model_dir / _ENCODER),
            decoder=str(model_dir / _DECODER),
            joiner=str(model_dir / _JOINER),
            num_threads=num_threads,
            keywords_file=str(keywords_file),
            keywords_threshold=threshold,
            provider="cpu",
        )
        self._stream = self._spotter.create_stream()
        logger.info(f"KwsWakeWord 初始化完成 (threshold={threshold}, model_dir={model_dir})")

    def process(self, pcm: np.ndarray) -> int:
        """处理一个音频块，返回 0 表示检测到唤醒词，-1 表示未检测到。"""
        if self._cooldown_remaining > 0:
            self._cooldown_remaining -= 1
            return -1
        samples = pcm.astype(np.float32) / 32768.0
        self._stream.accept_waveform(self.sample_rate, samples)
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            result = self._spotter.get_result(self._stream)
            if result:
                self._spotter.reset_stream(self._stream)
                self._cooldown_remaining = self._cooldown_chunks
                return 0
        return -1

    def reset(self) -> None:
        """重置内部流与冷却状态。"""
        self._stream = self._spotter.create_stream()
        self._cooldown_remaining = 0
