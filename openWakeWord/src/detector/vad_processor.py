"""
VAD (Voice Activity Detection) 处理器

使用 Silero VAD 检测语音活动，减少静音段误触发。
"""

import numpy as np
import torch
from typing import List, Tuple, Optional


class VADProcessor:
    """语音活动检测处理器"""

    def __init__(
        self,
        threshold: float = 0.5,
        min_speech_duration_ms: int = 250,
        min_silence_duration_ms: int = 100,
        window_size_samples: int = 512,
        device: str = "cpu",
    ):
        """
        初始化 VAD 处理器

        Args:
            threshold: 语音检测阈值 (0-1)
            min_speech_duration_ms: 最小语音段时长（毫秒）
            min_silence_duration_ms: 最小静音段时长（毫秒）
            window_size_samples: VAD 窗口大小（采样点数）
            device: 计算设备
        """
        self.threshold = threshold
        self.min_speech_duration_ms = min_speech_duration_ms
        self.min_silence_duration_ms = min_silence_duration_ms
        self.window_size_samples = window_size_samples
        self.device = torch.device(device)

        # 加载 Silero VAD 模型
        self.model, self.utils = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            force_reload=False,
            onnx=False,
        )
        self.model.to(self.device)

        # 获取工具函数
        (self.get_speech_timestamps, _, _, _, _) = self.utils

        # 采样率
        self.sample_rate = 16000

    def is_speech(self, audio_chunk: np.ndarray) -> bool:
        """
        检测音频块是否包含语音

        Args:
            audio_chunk: 音频数据 (int16 或 float32)

        Returns:
            True 如果检测到语音，否则 False
        """
        # 转换为 float32
        if audio_chunk.dtype == np.int16:
            audio_float = audio_chunk.astype(np.float32) / 32768.0
        else:
            audio_float = audio_chunk.astype(np.float32)

        # 确保长度足够
        if len(audio_float) < self.window_size_samples:
            return False

        # 转换为 torch 张量
        audio_tensor = torch.from_numpy(audio_float).to(self.device)

        # 获取语音概率
        with torch.no_grad():
            speech_prob = self.model(audio_tensor, self.sample_rate).item()

        return speech_prob >= self.threshold

    def get_speech_segments(
        self, audio: np.ndarray, return_probs: bool = False
    ) -> List[Tuple[int, int]] | Tuple[List[Tuple[int, int]], np.ndarray]:
        """
        获取音频中的语音段时间戳

        Args:
            audio: 音频数据 (int16 或 float32)
            return_probs: 是否返回语音概率

        Returns:
            语音段列表 [(start_sample, end_sample), ...]
            如果 return_probs=True，还返回语音概率数组
        """
        # 转换为 float32
        if audio.dtype == np.int16:
            audio_float = audio.astype(np.float32) / 32768.0
        else:
            audio_float = audio.astype(np.float32)

        # 转换为 torch 张量
        audio_tensor = torch.from_numpy(audio_float).to(self.device)

        # 获取语音时间戳
        speech_timestamps = self.get_speech_timestamps(
            audio_tensor,
            self.model,
            threshold=self.threshold,
            sampling_rate=self.sample_rate,
            min_speech_duration_ms=self.min_speech_duration_ms,
            min_silence_duration_ms=self.min_silence_duration_ms,
            window_size_samples=self.window_size_samples,
        )

        # 转换为采样点索引
        segments = [(ts["start"], ts["end"]) for ts in speech_timestamps]

        if return_probs:
            # 计算每个窗口的语音概率
            probs = self._compute_speech_probs(audio_float)
            return segments, probs

        return segments

    def _compute_speech_probs(self, audio: np.ndarray) -> np.ndarray:
        """计算每个窗口的语音概率"""
        n_windows = len(audio) // self.window_size_samples
        probs = np.zeros(n_windows)

        for i in range(n_windows):
            start = i * self.window_size_samples
            end = start + self.window_size_samples
            window = audio[start:end]

            if len(window) < self.window_size_samples:
                break

            window_tensor = torch.from_numpy(window).to(self.device)
            with torch.no_grad():
                prob = self.model(window_tensor, self.sample_rate).item()
            probs[i] = prob

        return probs

    def filter_speech(self, audio: np.ndarray) -> np.ndarray:
        """
        过滤音频，只保留语音段

        Args:
            audio: 音频数据

        Returns:
            过滤后的音频数据
        """
        segments = self.get_speech_segments(audio)

        if not segments:
            return np.array([], dtype=audio.dtype)

        # 拼接所有语音段
        speech_audio = []
        for start, end in segments:
            speech_audio.append(audio[start:end])

        return np.concatenate(speech_audio)

    def has_speech(self, audio: np.ndarray, min_duration_ms: int = 250) -> bool:
        """
        检查音频是否包含足够长的语音

        Args:
            audio: 音频数据
            min_duration_ms: 最小语音时长（毫秒）

        Returns:
            True 如果包含足够长的语音
        """
        segments = self.get_speech_segments(audio)

        min_samples = int(min_duration_ms * self.sample_rate / 1000)

        for start, end in segments:
            if end - start >= min_samples:
                return True

        return False


class StreamingVADProcessor:
    """流式 VAD 处理器，用于实时音频流"""

    def __init__(
        self,
        threshold: float = 0.5,
        window_size_samples: int = 512,
        device: str = "cpu",
    ):
        """
        初始化流式 VAD 处理器

        Args:
            threshold: 语音检测阈值
            window_size_samples: VAD 窗口大小
            device: 计算设备
        """
        self.threshold = threshold
        self.window_size_samples = window_size_samples
        self.device = torch.device(device)

        # 加载 Silero VAD 模型
        self.model, self.utils = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            force_reload=False,
            onnx=False,
        )
        self.model.to(self.device)

        self.sample_rate = 16000

        # 状态跟踪
        self.speech_active = False
        self.silence_counter = 0
        self.speech_counter = 0

    def process_chunk(self, audio_chunk: np.ndarray) -> Tuple[bool, float]:
        """
        处理音频块，返回是否包含语音和语音概率

        Args:
            audio_chunk: 音频数据块

        Returns:
            (is_speech, speech_prob)
        """
        # 转换为 float32
        if audio_chunk.dtype == np.int16:
            audio_float = audio_chunk.astype(np.float32) / 32768.0
        else:
            audio_float = audio_chunk.astype(np.float32)

        # 确保长度足够
        if len(audio_float) < self.window_size_samples:
            return False, 0.0

        # 取最后 window_size_samples 个采样点
        audio_float = audio_float[-self.window_size_samples:]

        # 转换为 torch 张量
        audio_tensor = torch.from_numpy(audio_float).to(self.device)

        # 获取语音概率
        with torch.no_grad():
            speech_prob = self.model(audio_tensor, self.sample_rate).item()

        is_speech = speech_prob >= self.threshold

        # 更新状态
        if is_speech:
            self.speech_counter += 1
            self.silence_counter = 0
        else:
            self.silence_counter += 1
            self.speech_counter = 0

        # 状态转换
        if not self.speech_active and self.speech_counter >= 3:
            self.speech_active = True
        elif self.speech_active and self.silence_counter >= 10:
            self.speech_active = False

        return self.speech_active, speech_prob

    def reset(self):
        """重置状态"""
        self.speech_active = False
        self.silence_counter = 0
        self.speech_counter = 0
