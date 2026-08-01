"""
噪声抑制模块

使用 Speex DSP 进行噪声抑制，提升嘈杂环境下的语音质量。
"""

import numpy as np
from typing import Optional


class NoiseSuppressor:
    """噪声抑制器"""

    def __init__(
        self,
        sample_rate: int = 16000,
        frame_size: int = 256,
        noise_suppress_level: int = -15,
        echo_suppress_level: int = -40,
    ):
        """
        初始化噪声抑制器

        Args:
            sample_rate: 采样率
            frame_size: 帧大小
            noise_suppress_level: 噪声抑制级别 (dB)
            echo_suppress_level: 回声抑制级别 (dB)
        """
        self.sample_rate = sample_rate
        self.frame_size = frame_size
        self.noise_suppress_level = noise_suppress_level
        self.echo_suppress_level = echo_suppress_level

        # 尝试导入 speexdsp
        try:
            from speexdsp import EchoCanceller
            self.speex_available = True
            self.echo_canceller = EchoCanceller(frame_size, sample_rate)
        except ImportError:
            print("警告: speexdsp 未安装，噪声抑制功能将不可用")
            print("安装命令: pip install speexdsp")
            self.speex_available = False
            self.echo_canceller = None

    def process(self, audio_chunk: np.ndarray) -> np.ndarray:
        """
        处理音频块，应用噪声抑制

        Args:
            audio_chunk: 音频数据 (int16)

        Returns:
            处理后的音频数据
        """
        if not self.speex_available:
            return audio_chunk

        # 确保音频长度是帧大小的倍数
        n_frames = len(audio_chunk) // self.frame_size
        if n_frames == 0:
            return audio_chunk

        # 截断到整数帧
        audio_chunk = audio_chunk[: n_frames * self.frame_size]

        # 处理每一帧
        processed_frames = []
        for i in range(n_frames):
            start = i * self.frame_size
            end = start + self.frame_size
            frame = audio_chunk[start:end]

            # 应用噪声抑制
            processed_frame = self._process_frame(frame)
            processed_frames.append(processed_frame)

        return np.concatenate(processed_frames)

    def _process_frame(self, frame: np.ndarray) -> np.ndarray:
        """处理单个音频帧"""
        if not self.speex_available:
            return frame

        # 使用 Speex 进行噪声抑制
        # 注意：speexdsp 的 Python 绑定可能不完全支持所有功能
        # 这里提供一个基本的实现框架

        # 简单的谱减法噪声抑制（作为备选方案）
        return self._spectral_subtraction(frame)

    def _spectral_subtraction(self, frame: np.ndarray, alpha: float = 2.0, beta: float = 0.01) -> np.ndarray:
        """
        谱减法噪声抑制

        Args:
            frame: 音频帧
            alpha: 过减因子
            beta: 噪声底限因子

        Returns:
            处理后的音频帧
        """
        # 转换为浮点数
        frame_float = frame.astype(np.float32) / 32768.0

        # FFT
        fft_frame = np.fft.rfft(frame_float)
        magnitude = np.abs(fft_frame)
        phase = np.angle(fft_frame)

        # 估计噪声谱（使用前几帧的平均值）
        if not hasattr(self, "_noise_spectrum"):
            self._noise_spectrum = magnitude.copy()
        else:
            # 更新噪声谱估计
            self._noise_spectrum = 0.9 * self._noise_spectrum + 0.1 * magnitude

        # 谱减
        magnitude_clean = magnitude - alpha * self._noise_spectrum
        magnitude_clean = np.maximum(magnitude_clean, beta * magnitude)

        # 重建信号
        fft_clean = magnitude_clean * np.exp(1j * phase)
        frame_clean = np.fft.irfft(fft_clean)

        # 转换回 int16
        frame_clean = np.clip(frame_clean * 32768.0, -32768, 32767).astype(np.int16)

        return frame_clean

    def reset(self):
        """重置噪声抑制器状态"""
        if hasattr(self, "_noise_spectrum"):
            del self._noise_spectrum


class AdaptiveNoiseSuppressor:
    """自适应噪声抑制器"""

    def __init__(
        self,
        sample_rate: int = 16000,
        frame_size: int = 256,
        adaptation_rate: float = 0.1,
    ):
        """
        初始化自适应噪声抑制器

        Args:
            sample_rate: 采样率
            frame_size: 帧大小
            adaptation_rate: 自适应速率
        """
        self.sample_rate = sample_rate
        self.frame_size = frame_size
        self.adaptation_rate = adaptation_rate

        # 噪声估计
        self.noise_estimate = None
        self.noise_variance = None

    def process(self, audio_chunk: np.ndarray, vad_prob: Optional[float] = None) -> np.ndarray:
        """
        处理音频块，自适应噪声抑制

        Args:
            audio_chunk: 音频数据 (int16)
            vad_prob: VAD 语音概率（可选）

        Returns:
            处理后的音频数据
        """
        # 转换为浮点数
        audio_float = audio_chunk.astype(np.float32) / 32768.0

        # 分帧处理
        n_frames = len(audio_float) // self.frame_size
        if n_frames == 0:
            return audio_chunk

        processed_frames = []
        for i in range(n_frames):
            start = i * self.frame_size
            end = start + self.frame_size
            frame = audio_float[start:end]

            # 更新噪声估计
            if vad_prob is not None and vad_prob < 0.3:
                # 静音段，更新噪声估计
                self._update_noise_estimate(frame)

            # 应用噪声抑制
            if self.noise_estimate is not None:
                frame_clean = self._suppress_noise(frame)
            else:
                frame_clean = frame

            processed_frames.append(frame_clean)

        # 拼接并转换回 int16
        processed = np.concatenate(processed_frames)
        processed = np.clip(processed * 32768.0, -32768, 32767).astype(np.int16)

        return processed

    def _update_noise_estimate(self, frame: np.ndarray):
        """更新噪声估计"""
        if self.noise_estimate is None:
            self.noise_estimate = frame.copy()
            self.noise_variance = np.var(frame)
        else:
            # 指数加权平均
            self.noise_estimate = (
                (1 - self.adaptation_rate) * self.noise_estimate + self.adaptation_rate * frame
            )
            self.noise_variance = (
                (1 - self.adaptation_rate) * self.noise_variance + self.adaptation_rate * np.var(frame)
            )

    def _suppress_noise(self, frame: np.ndarray) -> np.ndarray:
        """抑制噪声"""
        # 维纳滤波
        signal_variance = np.var(frame)
        noise_variance = self.noise_variance

        if noise_variance > 0:
            gain = signal_variance / (signal_variance + noise_variance)
            gain = max(gain, 0.1)  # 最小增益限制
        else:
            gain = 1.0

        return frame * gain

    def reset(self):
        """重置状态"""
        self.noise_estimate = None
        self.noise_variance = None
