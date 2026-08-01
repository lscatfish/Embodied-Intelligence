"""
噪声混合器

将不同类型的噪声混合到语音中，模拟真实环境。
"""

import numpy as np
from pathlib import Path
from typing import List, Optional
import scipy.io.wavfile


class NoiseMixer:
    """噪声混合器"""

    def __init__(
        self,
        noise_dirs: List[Path],
        sample_rate: int = 16000,
    ):
        """
        初始化噪声混合器

        Args:
            noise_dirs: 噪声文件目录列表
            sample_rate: 采样率
        """
        self.noise_dirs = noise_dirs
        self.sample_rate = sample_rate

        # 加载噪声文件列表
        self.noise_files = []
        for noise_dir in noise_dirs:
            if noise_dir.exists():
                self.noise_files.extend(list(noise_dir.glob("*.wav")))

        if not self.noise_files:
            print("警告: 没有找到噪声文件")

    def mix_noise(
        self,
        audio: np.ndarray,
        noise: Optional[np.ndarray] = None,
        snr_db: Optional[float] = None,
    ) -> np.ndarray:
        """
        混合噪声到音频中

        Args:
            audio: 音频数据 (int16)
            noise: 噪声数据 (int16)，None 则随机选择
            snr_db: 信噪比（dB），None 则随机选择

        Returns:
            处理后的音频数据
        """
        # 随机选择噪声
        if noise is None:
            if not self.noise_files:
                return audio
            noise_file = np.random.choice(self.noise_files)
            noise = self._load_noise(noise_file)

        # 随机选择 SNR
        if snr_db is None:
            snr_db = np.random.uniform(5, 20)

        # 调整噪声长度
        if len(noise) < len(audio):
            # 循环噪声
            n_repeats = int(np.ceil(len(audio) / len(noise)))
            noise = np.tile(noise, n_repeats)
        noise = noise[: len(audio)]

        # 转换为浮点数
        audio_float = audio.astype(np.float32) / 32768.0
        noise_float = noise.astype(np.float32) / 32768.0

        # 计算功率
        signal_power = np.mean(audio_float ** 2)
        noise_power = np.mean(noise_float ** 2)

        # 调整噪声功率以达到目标 SNR
        target_noise_power = signal_power / (10 ** (snr_db / 10))
        noise_scale = np.sqrt(target_noise_power / (noise_power + 1e-8))
        noise_float = noise_float * noise_scale

        # 混合
        audio_mixed = audio_float + noise_float

        # 转换回 int16
        audio_mixed = np.clip(audio_mixed * 32768.0, -32768, 32767).astype(np.int16)

        return audio_mixed

    def _load_noise(self, noise_file: Path) -> np.ndarray:
        """加载噪声文件"""
        sr, noise = scipy.io.wavfile.read(str(noise_file))

        # 重采样
        if sr != self.sample_rate:
            from scipy.signal import resample
            n_samples = int(len(noise) * self.sample_rate / sr)
            noise = resample(noise.astype(np.float64), n_samples).astype(np.int16)

        # 转换为单声道
        if len(noise.shape) > 1:
            noise = noise.mean(axis=1).astype(np.int16)

        return noise

    def mix_random_noise(
        self,
        audio: np.ndarray,
        snr_range: tuple = (5, 20),
    ) -> np.ndarray:
        """
        混合随机噪声

        Args:
            audio: 音频数据
            snr_range: SNR 范围 (dB)

        Returns:
            处理后的音频数据
        """
        snr_db = np.random.uniform(*snr_range)
        return self.mix_noise(audio, snr_db=snr_db)

    def batch_mix_noise(
        self,
        audio_list: list,
        n_noise_per_audio: int = 2,
        snr_range: tuple = (5, 20),
    ) -> list:
        """
        批量混合噪声

        Args:
            audio_list: 音频数据列表
            n_noise_per_audio: 每个音频混合的噪声次数
            snr_range: SNR 范围 (dB)

        Returns:
            处理后的音频数据列表
        """
        result = []
        for audio in audio_list:
            # 原始音频
            result.append(audio)
            # 添加噪声版本
            for _ in range(n_noise_per_audio):
                noisy_audio = self.mix_random_noise(audio, snr_range)
                result.append(noisy_audio)
        return result
