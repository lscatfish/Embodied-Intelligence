"""
远场模拟器

模拟远场拾音效果，包括距离衰减、低通滤波等。
"""

import numpy as np
from scipy import signal
from typing import Optional


class FarFieldSimulator:
    """远场模拟器"""

    def __init__(self, sample_rate: int = 16000):
        """
        初始化远场模拟器

        Args:
            sample_rate: 采样率
        """
        self.sample_rate = sample_rate

    def apply_distance_attenuation(
        self,
        audio: np.ndarray,
        distance: float,
        reference_distance: float = 1.0,
    ) -> np.ndarray:
        """
        应用距离衰减

        Args:
            audio: 音频数据 (int16)
            distance: 距离（米）
            reference_distance: 参考距离（米）

        Returns:
            处理后的音频数据
        """
        # 距离衰减因子（反平方定律）
        attenuation = (reference_distance / distance) ** 2

        # 应用衰减
        audio_float = audio.astype(np.float32) / 32768.0
        audio_float = audio_float * attenuation

        # 转换回 int16
        audio_attenuated = np.clip(audio_float * 32768.0, -32768, 32767).astype(np.int16)

        return audio_attenuated

    def apply_lowpass_filter(
        self,
        audio: np.ndarray,
        cutoff_freq: float,
        order: int = 5,
    ) -> np.ndarray:
        """
        应用低通滤波器（模拟空气吸收）

        Args:
            audio: 音频数据 (int16)
            cutoff_freq: 截止频率（Hz）
            order: 滤波器阶数

        Returns:
            处理后的音频数据
        """
        # 设计低通滤波器
        nyquist = self.sample_rate / 2
        normal_cutoff = cutoff_freq / nyquist
        b, a = signal.butter(order, normal_cutoff, btype="low", analog=False)

        # 应用滤波器
        audio_float = audio.astype(np.float32) / 32768.0
        audio_filtered = signal.filtfilt(b, a, audio_float)

        # 转换回 int16
        audio_filtered = np.clip(audio_filtered * 32768.0, -32768, 32767).astype(np.int16)

        return audio_filtered

    def apply_far_field_effect(
        self,
        audio: np.ndarray,
        distance: Optional[float] = None,
        add_noise: bool = True,
        snr_db: Optional[float] = None,
    ) -> np.ndarray:
        """
        应用完整的远场效果

        Args:
            audio: 音频数据 (int16)
            distance: 距离（米），None 则随机选择
            add_noise: 是否添加环境噪声
            snr_db: 信噪比（dB），None 则随机选择

        Returns:
            处理后的音频数据
        """
        # 随机选择距离
        if distance is None:
            distance = np.random.uniform(1.0, 5.0)

        # 1. 距离衰减
        audio_far = self.apply_distance_attenuation(audio, distance)

        # 2. 低通滤波（模拟空气吸收）
        # 距离越远，截止频率越低
        cutoff_freq = 8000 - (distance - 1.0) * 1000  # 8kHz -> 4kHz
        cutoff_freq = max(cutoff_freq, 4000)
        audio_far = self.apply_lowpass_filter(audio_far, cutoff_freq)

        # 3. 添加环境噪声
        if add_noise:
            if snr_db is None:
                snr_db = np.random.uniform(10, 25)
            audio_far = self._add_noise(audio_far, snr_db)

        return audio_far

    def _add_noise(self, audio: np.ndarray, snr_db: float) -> np.ndarray:
        """
        添加噪声

        Args:
            audio: 音频数据 (int16)
            snr_db: 信噪比（dB）

        Returns:
            处理后的音频数据
        """
        # 转换为浮点数
        audio_float = audio.astype(np.float32) / 32768.0

        # 计算信号功率
        signal_power = np.mean(audio_float ** 2)

        # 计算噪声功率
        noise_power = signal_power / (10 ** (snr_db / 10))

        # 生成噪声
        noise = np.random.normal(0, np.sqrt(noise_power), len(audio_float))

        # 添加噪声
        audio_noisy = audio_float + noise

        # 转换回 int16
        audio_noisy = np.clip(audio_noisy * 32768.0, -32768, 32767).astype(np.int16)

        return audio_noisy

    def batch_apply_far_field(
        self,
        audio_list: list,
        n_far_field_per_audio: int = 2,
    ) -> list:
        """
        批量应用远场效果

        Args:
            audio_list: 音频数据列表
            n_far_field_per_audio: 每个音频应用的远场效果次数

        Returns:
            处理后的音频数据列表
        """
        result = []
        for audio in audio_list:
            # 原始音频
            result.append(audio)
            # 添加远场版本
            for _ in range(n_far_field_per_audio):
                far_audio = self.apply_far_field_effect(audio)
                result.append(far_audio)
        return result
