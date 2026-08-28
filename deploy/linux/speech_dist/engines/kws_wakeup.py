# SPDX-License-Identifier: Apache-2.0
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

# KWS 模型布局的唯一来源：pc_service 健康检查引用这里的常量与函数，换模型只改这一处。
# 本文件为 src/embodied_agent/speech/engines/kws_wakeup.py 的铺平拷贝（同步纪律见 speech/AGENTS.md）。
KWS_MODEL_DIR_NAME = "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
KWS_TOKENS_FILE = "tokens.txt"
KWS_PRECISIONS = ("fp32", "int8")
_MODEL_STEM = "epoch-12-avg-2-chunk-16-left-64"


def kws_model_files(precision: str = "fp32") -> tuple[str, str, str]:
    """返回 (encoder, decoder, joiner) 文件名；precision="int8" 时用量化版本。"""
    if precision not in KWS_PRECISIONS:
        raise ValueError(f"KWS 精度必须是 {' / '.join(KWS_PRECISIONS)} 之一: {precision}")
    suffix = ".int8.onnx" if precision == "int8" else ".onnx"
    return (
        f"encoder-{_MODEL_STEM}{suffix}",
        f"decoder-{_MODEL_STEM}{suffix}",
        f"joiner-{_MODEL_STEM}{suffix}",
    )


def kws_required_files(precision: str = "fp32") -> list[str]:
    """KWS 模型目录必需文件（encoder/decoder/joiner/tokens）。"""
    return [*kws_model_files(precision), KWS_TOKENS_FILE]


def kws_model_ready(model_dir: str | Path, keywords_file: str | Path, precision: str = "fp32") -> bool:
    """健康/就绪检查口径：模型四件套与关键词文件均存在。"""
    model_dir = Path(model_dir)
    files_ok = all((model_dir / name).exists() for name in kws_required_files(precision))
    return files_ok and Path(keywords_file).exists()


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
        precision: str = "fp32",
    ) -> None:
        if sherpa_onnx is None:
            raise RuntimeError("sherpa_onnx is required for KwsWakeWord")
        model_dir = Path(model_dir)
        keywords_file = Path(keywords_file)
        encoder, decoder, joiner = kws_model_files(precision)
        for name in (encoder, decoder, joiner, KWS_TOKENS_FILE):
            if not (model_dir / name).exists():
                raise FileNotFoundError(f"KWS model file missing: {model_dir / name}")
        if not keywords_file.exists():
            raise FileNotFoundError(f"KWS keywords file missing: {keywords_file}")

        self._threshold = threshold
        self._cooldown_chunks = cooldown_chunks
        self._cooldown_remaining = 0
        self._spotter = sherpa_onnx.KeywordSpotter(
            tokens=str(model_dir / KWS_TOKENS_FILE),
            encoder=str(model_dir / encoder),
            decoder=str(model_dir / decoder),
            joiner=str(model_dir / joiner),
            num_threads=num_threads,
            keywords_file=str(keywords_file),
            keywords_threshold=threshold,
            provider="cpu",
        )
        self._stream = self._spotter.create_stream()
        logger.info(f"KwsWakeWord 初始化完成 (threshold={threshold}, precision={precision}, model_dir={model_dir})")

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
