"""openWakeWord 唤醒词引擎：基于 embedding + sklearn 分类器。

替代 Azure KeywordRecognizer，接口与 WakeWordEngine 完全一致。
纯 CPU 推理，无会话/流模型，不存在 write 阻塞问题。
"""

from __future__ import annotations

import pickle
from collections import deque
from pathlib import Path

import numpy as np
import onnxruntime as ort
from loguru import logger

from .base import WakeWordEngine

N_FEATURE_FRAMES = 16
MELSPEC_WINDOW = 76
MELSPEC_STEP = 8
CHUNK_SIZE = 1280  # 80ms at 16kHz


class OwwWakeWord(WakeWordEngine):
    """openWakeWord embedding + LogisticRegression 唤醒词检测。"""

    sample_rate: int = 16000
    frame_length: int = 1600

    def __init__(
        self,
        model_dir: str | Path,
        classifier_path: str | Path,
        threshold: float = 0.9,
        cooldown_chunks: int = 25,
    ) -> None:
        model_dir = Path(model_dir)
        classifier_path = Path(classifier_path)

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._melspec = ort.InferenceSession(
            str(model_dir / "melspectrogram.onnx"), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._embedding = ort.InferenceSession(
            str(model_dir / "embedding_model.onnx"), sess_options=opts, providers=["CPUExecutionProvider"]
        )

        with open(classifier_path, "rb") as f:
            data = pickle.load(f)  # noqa: S301 - 本地可信模型文件
        self._clf = data["model"]
        self._threshold = threshold
        self._cooldown_chunks = cooldown_chunks

        self._audio_buf = np.empty(0, dtype=np.int16)
        self._melspec_buf = np.ones((MELSPEC_WINDOW, 32), dtype=np.float32)
        self._emb_buf: deque[np.ndarray] = deque(maxlen=N_FEATURE_FRAMES)
        self._cooldown_remaining = 0

        logger.info(f"OwwWakeWord 初始化完成 (threshold={threshold}, model_dir={model_dir})")

    def process(self, pcm: np.ndarray) -> int:
        """处理一个音频块，返回 0 表示检测到唤醒词，-1 表示未检测到。"""
        if pcm.dtype != np.int16:
            pcm = pcm.astype(np.int16)

        if self._cooldown_remaining > 0:
            self._cooldown_remaining -= 1
            return -1

        self._audio_buf = np.concatenate([self._audio_buf, pcm])

        while len(self._audio_buf) >= CHUNK_SIZE:
            chunk = self._audio_buf[:CHUNK_SIZE]
            self._audio_buf = self._audio_buf[CHUNK_SIZE:]
            self._process_chunk(chunk)

        if len(self._emb_buf) == N_FEATURE_FRAMES:
            feature = np.concatenate(list(self._emb_buf)).reshape(1, -1)
            prob = self._clf.predict_proba(feature)[0][1]
            if prob >= self._threshold:
                self._cooldown_remaining = self._cooldown_chunks
                self._emb_buf.clear()
                return 0

        return -1

    def reset(self) -> None:
        """重置内部缓冲区。"""
        self._audio_buf = np.empty(0, dtype=np.int16)
        self._melspec_buf = np.ones((MELSPEC_WINDOW, 32), dtype=np.float32)
        self._emb_buf.clear()
        self._cooldown_remaining = 0

    def _process_chunk(self, chunk: np.ndarray) -> None:
        """处理 1280 样本的音频块，更新 melspec 和 embedding 缓冲。"""
        audio = chunk.astype(np.float32)[None,]
        outputs = self._melspec.run(None, {"input": audio})
        spec = np.squeeze(outputs[0])
        spec = spec / 10 + 2

        self._melspec_buf = np.vstack([self._melspec_buf, spec])
        if self._melspec_buf.shape[0] > MELSPEC_WINDOW:
            self._melspec_buf = self._melspec_buf[-MELSPEC_WINDOW:]

        if self._melspec_buf.shape[0] == MELSPEC_WINDOW:
            batch = self._melspec_buf[None, :, :, None].astype(np.float32)
            emb = self._embedding.run(None, {"input_1": batch})[0]
            emb = emb.reshape(-1)
            self._emb_buf.append(emb)
