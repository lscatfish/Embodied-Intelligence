"""
混响模拟器

使用 pyroomacoustics 模拟不同房间环境的混响效果。
"""

import numpy as np
from typing import Optional, Tuple


class ReverbSimulator:
    """混响模拟器"""

    def __init__(
        self,
        sample_rate: int = 16000,
        room_sizes: list = None,
        rt60_range: Tuple[float, float] = (0.2, 0.8),
    ):
        """
        初始化混响模拟器

        Args:
            sample_rate: 采样率
            room_sizes: 房间尺寸列表 [(length, width, height), ...]
            rt60_range: 混响时间范围 (秒)
        """
        self.sample_rate = sample_rate

        # 默认房间尺寸（小型会议室到大型教室）
        if room_sizes is None:
            room_sizes = [
                (3.0, 4.0, 2.5),   # 小型办公室
                (5.0, 6.0, 3.0),   # 中型会议室
                (8.0, 10.0, 3.5),  # 大型教室
                (10.0, 12.0, 4.0), # 演讲厅
            ]
        self.room_sizes = room_sizes
        self.rt60_range = rt60_range

        # 尝试导入 pyroomacoustics
        try:
            import pyroomacoustics as pra
            self.pra = pra
            self.available = True
        except ImportError:
            print("警告: pyroomacoustics 未安装，混响模拟功能将不可用")
            print("安装命令: pip install pyroomacoustics")
            self.available = False

    def apply_reverb(
        self,
        audio: np.ndarray,
        room_size: Optional[Tuple[float, float, float]] = None,
        rt60: Optional[float] = None,
        mic_distance: Optional[float] = None,
    ) -> np.ndarray:
        """
        应用混响效果（简化版，使用指数衰减脉冲响应）

        Args:
            audio: 音频数据 (int16)
            room_size: 房间尺寸 (length, width, height)，None 则随机选择
            rt60: 混响时间（秒），None 则随机选择
            mic_distance: 麦克风距离（米），None 则随机选择

        Returns:
            处理后的音频数据
        """
        # 随机选择参数
        if rt60 is None:
            rt60 = np.random.uniform(*self.rt60_range)

        # 转换为浮点数
        audio_float = audio.astype(np.float32) / 32768.0

        # 生成简单的指数衰减脉冲响应（模拟混响）
        # 长度根据 rt60 计算
        ir_length = int(self.sample_rate * rt60 * 0.5)  # 脉冲响应长度
        t = np.arange(ir_length) / self.sample_rate
        # 指数衰减 + 一些随机反射
        ir = np.exp(-6.91 * t / rt60)  # -60dB 衰减
        # 添加早期反射
        n_reflections = np.random.randint(3, 8)
        for _ in range(n_reflections):
            delay = np.random.randint(100, ir_length // 2)
            gain = np.random.uniform(0.1, 0.5)
            if delay < ir_length:
                ir[delay] += gain * np.exp(-6.91 * t[delay] / rt60)

        # 归一化脉冲响应
        ir = ir / np.max(np.abs(ir) + 1e-8)

        # 应用卷积混响
        from scipy.signal import fftconvolve
        audio_reverb = fftconvolve(audio_float, ir, mode='full')

        # 截取与原始音频相同长度
        audio_reverb = audio_reverb[:len(audio)]

        # 混合原始信号和混响信号（保持一定直接声）
        mix_ratio = np.random.uniform(0.3, 0.7)  # 混响比例
        audio_mixed = (1 - mix_ratio) * audio_float + mix_ratio * audio_reverb

        # 归一化防止 clipping
        max_val = np.max(np.abs(audio_mixed))
        if max_val > 0.95:
            audio_mixed = audio_mixed * 0.95 / max_val

        # 转换回 int16
        audio_reverb = np.clip(audio_mixed * 32768.0, -32768, 32767).astype(np.int16)

        return audio_reverb

    def apply_random_reverb(self, audio: np.ndarray) -> np.ndarray:
        """
        应用随机混响效果

        Args:
            audio: 音频数据

        Returns:
            处理后的音频数据
        """
        return self.apply_reverb(audio)

    def batch_apply_reverb(
        self,
        audio_list: list,
        n_reverb_per_audio: int = 2,
    ) -> list:
        """
        批量应用混响效果

        Args:
            audio_list: 音频数据列表
            n_reverb_per_audio: 每个音频应用的混响次数

        Returns:
            处理后的音频数据列表
        """
        result = []
        for audio in audio_list:
            # 原始音频
            result.append(audio)
            # 添加混响版本
            for _ in range(n_reverb_per_audio):
                reverb_audio = self.apply_random_reverb(audio)
                result.append(reverb_audio)
        return result


class SimpleReverbSimulator:
    """简单混响模拟器（不依赖 pyroomacoustics）"""

    def __init__(self, sample_rate: int = 16000):
        """
        初始化简单混响模拟器

        Args:
            sample_rate: 采样率
        """
        self.sample_rate = sample_rate

    def apply_reverb(
        self,
        audio: np.ndarray,
        delay_ms: float = 50.0,
        decay: float = 0.5,
        n_echoes: int = 3,
    ) -> np.ndarray:
        """
        应用简单混响效果（多重回声）

        Args:
            audio: 音频数据 (int16)
            delay_ms: 延迟时间（毫秒）
            decay: 衰减系数
            n_echoes: 回声数量

        Returns:
            处理后的音频数据
        """
        # 转换为浮点数
        audio_float = audio.astype(np.float32) / 32768.0

        # 计算延迟采样数
        delay_samples = int(delay_ms * self.sample_rate / 1000)

        # 创建输出
        output = audio_float.copy()

        # 添加回声
        for i in range(1, n_echoes + 1):
            echo = np.zeros_like(audio_float)
            echo[delay_samples * i:] = audio_float[:-delay_samples * i] * (decay ** i)
            output += echo

        # 归一化
        output = output / (1 + sum(decay ** i for i in range(1, n_echoes + 1)))

        # 转换回 int16
        output = np.clip(output * 32768.0, -32768, 32767).astype(np.int16)

        return output

    def apply_random_reverb(self, audio: np.ndarray) -> np.ndarray:
        """应用随机混响效果"""
        delay_ms = np.random.uniform(30, 100)
        decay = np.random.uniform(0.3, 0.7)
        n_echoes = np.random.randint(2, 5)
        return self.apply_reverb(audio, delay_ms, decay, n_echoes)
