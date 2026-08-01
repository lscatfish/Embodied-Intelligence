"""
集成 VAD 的唤醒词检测器

结合 VAD 和唤醒词分类器，减少误唤醒。
"""

import time
from collections import deque
from pathlib import Path
from typing import Optional, Union

import numpy as np
import onnxruntime as ort

from .vad_processor import VADProcessor, StreamingVADProcessor


class WakeWordDetector:
    """唤醒词检测器（集成 VAD）"""

    def __init__(
        self,
        melspec_path: Union[str, Path],
        embedding_path: Union[str, Path],
        classifier,
        n_feature_frames: int = 16,
        vad_threshold: float = 0.5,
        detection_threshold: float = 0.6,
        cooldown_seconds: float = 2.0,
        use_vad: bool = True,
        device: str = "cpu",
    ):
        """
        初始化唤醒词检测器

        Args:
            melspec_path: melspectrogram ONNX 模型路径
            embedding_path: embedding ONNX 模型路径
            classifier: 唤醒词分类器
            n_feature_frames: 特征帧数
            vad_threshold: VAD 阈值
            detection_threshold: 检测阈值
            cooldown_seconds: 冷却时间（秒）
            use_vad: 是否使用 VAD
            device: 计算设备
        """
        self.n_feature_frames = n_feature_frames
        self.detection_threshold = detection_threshold
        self.cooldown_seconds = cooldown_seconds
        self.use_vad = use_vad
        self.device = device

        # 加载 ONNX 模型
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.melspec_model = ort.InferenceSession(
            str(melspec_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self.embedding_model = ort.InferenceSession(
            str(embedding_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )

        # 分类器
        self.classifier = classifier

        # VAD 处理器
        if use_vad:
            self.vad = StreamingVADProcessor(threshold=vad_threshold, device=device)
        else:
            self.vad = None

        # 缓冲区
        self.melspec_buffer = np.ones((76, 32), dtype=np.float32)
        self.embedding_buffer = deque(maxlen=n_feature_frames)

        # 状态
        self.last_detection_time = 0.0
        self.detection_count = 0

    def process_audio_chunk(self, audio_chunk: np.ndarray) -> Optional[dict]:
        """
        处理音频块，返回检测结果

        Args:
            audio_chunk: 音频数据 (int16)

        Returns:
            检测结果字典，如果未检测到唤醒词则返回 None
        """
        # VAD 检测
        if self.use_vad and self.vad is not None:
            is_speech, speech_prob = self.vad.process_chunk(audio_chunk)
            if not is_speech:
                return None

        # 提取 embedding
        embedding = self._extract_embedding(audio_chunk)
        if embedding is None:
            return None

        self.embedding_buffer.append(embedding.flatten())

        # 检查是否有足够的帧
        if len(self.embedding_buffer) < self.n_feature_frames:
            return None

        # 构建特征
        feature = np.array(list(self.embedding_buffer)).flatten().reshape(1, -1)

        # 预测概率
        prob = self.classifier.predict_proba(feature)[0][1]

        # 检测唤醒词
        now = time.time()
        if prob >= self.detection_threshold and (now - self.last_detection_time) > self.cooldown_seconds:
            self.detection_count += 1
            self.last_detection_time = now
            return {
                "detected": True,
                "probability": float(prob),
                "count": self.detection_count,
                "timestamp": now,
            }

        return {
            "detected": False,
            "probability": float(prob),
            "count": self.detection_count,
            "timestamp": now,
        }

    def _extract_embedding(self, audio_chunk: np.ndarray) -> Optional[np.ndarray]:
        """提取音频块的 embedding"""
        audio_float = audio_chunk.astype(np.float32)
        if len(audio_float.shape) < 2:
            audio_float = audio_float[None,]

        # 计算 melspectrogram
        outputs = self.melspec_model.run(None, {"input": audio_float})
        spec = np.squeeze(outputs[0])
        spec = spec / 10 + 2

        # 更新缓冲区
        self.melspec_buffer = np.vstack([self.melspec_buffer, spec])
        if self.melspec_buffer.shape[0] > 76:
            self.melspec_buffer = self.melspec_buffer[-76:]

        # 提取 embedding
        if self.melspec_buffer.shape[0] == 76:
            batch = self.melspec_buffer[None, :, :, None].astype(np.float32)
            embedding = self.embedding_model.run(None, {"input_1": batch})[0]
            return embedding

        return None

    def reset(self):
        """重置检测器状态"""
        self.melspec_buffer = np.ones((76, 32), dtype=np.float32)
        self.embedding_buffer.clear()
        if self.vad is not None:
            self.vad.reset()

    def get_stats(self) -> dict:
        """获取统计信息"""
        return {
            "detection_count": self.detection_count,
            "last_detection_time": self.last_detection_time,
            "buffer_size": len(self.embedding_buffer),
        }
