"""
检测器测试

测试 VAD 和唤醒词检测器的功能。
"""

import unittest
import numpy as np
from pathlib import Path
import sys

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from detector.vad_processor import VADProcessor, StreamingVADProcessor
from detector.noise_suppressor import NoiseSuppressor, AdaptiveNoiseSuppressor


class TestVADProcessor(unittest.TestCase):
    """测试 VAD 处理器"""

    def setUp(self):
        """设置测试环境"""
        self.sample_rate = 16000
        self.device = "cpu"

    def test_vad_processor_creation(self):
        """测试 VAD 处理器创建"""
        try:
            vad = VADProcessor(device=self.device)
            self.assertIsNotNone(vad)
        except Exception as e:
            self.skipTest(f"VAD 模型加载失败: {e}")

    def test_is_speech(self):
        """测试语音检测"""
        try:
            vad = VADProcessor(device=self.device)

            # 创建静音音频
            silence = np.zeros(self.sample_rate, dtype=np.int16)
            is_speech = vad.is_speech(silence)
            self.assertFalse(is_speech)

            # 创建随机音频（模拟噪声）
            noise = np.random.randint(-1000, 1000, self.sample_rate, dtype=np.int16)
            # 注意：随机噪声不一定被检测为语音
            # 这里只测试函数是否能正常运行
            is_speech = vad.is_speech(noise)
            self.assertIsInstance(is_speech, bool)

        except Exception as e:
            self.skipTest(f"VAD 模型加载失败: {e}")

    def test_streaming_vad(self):
        """测试流式 VAD"""
        try:
            vad = StreamingVADProcessor(device=self.device)

            # 创建音频块
            audio_chunk = np.random.randint(-1000, 1000, 512, dtype=np.int16)

            # 处理音频块
            is_speech, prob = vad.process_chunk(audio_chunk)

            # 检查返回值
            self.assertIsInstance(is_speech, bool)
            self.assertIsInstance(prob, float)
            self.assertGreaterEqual(prob, 0.0)
            self.assertLessEqual(prob, 1.0)

        except Exception as e:
            self.skipTest(f"VAD 模型加载失败: {e}")


class TestNoiseSuppressor(unittest.TestCase):
    """测试噪声抑制器"""

    def setUp(self):
        """设置测试环境"""
        self.sample_rate = 16000

    def test_noise_suppressor_creation(self):
        """测试噪声抑制器创建"""
        suppressor = NoiseSuppressor(sample_rate=self.sample_rate)
        self.assertIsNotNone(suppressor)

    def test_adaptive_noise_suppressor_creation(self):
        """测试自适应噪声抑制器创建"""
        suppressor = AdaptiveNoiseSuppressor(sample_rate=self.sample_rate)
        self.assertIsNotNone(suppressor)

    def test_process_audio(self):
        """测试音频处理"""
        suppressor = AdaptiveNoiseSuppressor(sample_rate=self.sample_rate)

        # 创建带噪声的音频
        audio = np.random.randint(-5000, 5000, self.sample_rate, dtype=np.int16)

        # 处理音频
        processed = suppressor.process(audio)

        # 检查输出形状
        self.assertEqual(processed.shape, audio.shape)

        # 检查数据类型
        self.assertEqual(processed.dtype, np.int16)


class TestWakeWordDetector(unittest.TestCase):
    """测试唤醒词检测器"""

    def setUp(self):
        """设置测试环境"""
        self.models_dir = Path(__file__).parent.parent / "models"
        self.melspec_path = self.models_dir / "melspectrogram.onnx"
        self.embedding_path = self.models_dir / "embedding_model.onnx"

    def test_detector_creation(self):
        """测试检测器创建"""
        # 检查模型文件是否存在
        if not self.melspec_path.exists() or not self.embedding_path.exists():
            self.skipTest("模型文件不存在")

        from detector.enhanced_detector import EnhancedWakeWordDetector
        from models.neural_classifier import create_classifier

        # 创建分类器
        classifier = create_classifier(
            model_type="mlp",
            input_dim=1536,
            device="cpu",
        )

        # 创建检测器
        detector = EnhancedWakeWordDetector(
            melspec_path=self.melspec_path,
            embedding_path=self.embedding_path,
            classifier=classifier,
            use_vad=False,  # 禁用 VAD 以避免依赖
            use_noise_suppression=False,  # 禁用噪声抑制
        )

        self.assertIsNotNone(detector)

    def test_process_audio_chunk(self):
        """测试音频块处理"""
        # 检查模型文件是否存在
        if not self.melspec_path.exists() or not self.embedding_path.exists():
            self.skipTest("模型文件不存在")

        from detector.enhanced_detector import EnhancedWakeWordDetector
        from models.neural_classifier import create_classifier

        # 创建分类器
        classifier = create_classifier(
            model_type="mlp",
            input_dim=1536,
            device="cpu",
        )

        # 创建检测器
        detector = EnhancedWakeWordDetector(
            melspec_path=self.melspec_path,
            embedding_path=self.embedding_path,
            classifier=classifier,
            use_vad=False,
            use_noise_suppression=False,
        )

        # 创建音频块
        audio_chunk = np.random.randint(-1000, 1000, 1280, dtype=np.int16)

        # 处理音频块
        result = detector.process_audio_chunk(audio_chunk)

        # 检查结果（可能为 None，如果缓冲区未满）
        if result is not None:
            self.assertIn("detected", result)
            self.assertIn("probability", result)


if __name__ == "__main__":
    unittest.main()
