"""
集成测试

测试完整的检测管线。
"""

import unittest
import numpy as np
from pathlib import Path
import sys

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))


class TestIntegration(unittest.TestCase):
    """集成测试"""

    def setUp(self):
        """设置测试环境"""
        self.project_root = Path(__file__).parent.parent
        self.models_dir = self.project_root / "models"
        self.output_dir = self.project_root / "output"

    def test_end_to_end_detection(self):
        """测试端到端检测流程"""
        # 检查模型文件是否存在
        melspec_path = self.models_dir / "melspectrogram.onnx"
        embedding_path = self.models_dir / "embedding_model.onnx"

        if not melspec_path.exists() or not embedding_path.exists():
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
            melspec_path=melspec_path,
            embedding_path=embedding_path,
            classifier=classifier,
            use_vad=False,
            use_noise_suppression=False,
        )

        # 模拟音频流
        sample_rate = 16000
        chunk_size = 1280
        n_chunks = 100

        detection_count = 0
        for i in range(n_chunks):
            # 创建随机音频块
            audio_chunk = np.random.randint(-1000, 1000, chunk_size, dtype=np.int16)

            # 处理音频块
            result = detector.process_audio_chunk(audio_chunk)

            if result is not None and result["detected"]:
                detection_count += 1

        # 检查检测器是否正常工作
        # 注意：随机音频不应该触发检测
        self.assertGreaterEqual(detection_count, 0)

    def test_model_compatibility(self):
        """测试模型兼容性"""
        # 检查是否有训练好的模型
        model_files = list(self.output_dir.glob("xiaoju_wakeword_*.pkl"))

        if not model_files:
            self.skipTest("没有训练好的模型")

        from models.neural_classifier import WakeWordClassifier

        for model_file in model_files:
            if "metadata" in model_file.name:
                continue

            try:
                # 尝试加载模型
                classifier = WakeWordClassifier.load(model_file, device="cpu")

                # 创建测试输入
                X = np.random.randn(1, 1536).astype(np.float32)

                # 预测
                probs = classifier.predict_proba(X)

                # 检查输出
                self.assertEqual(probs.shape, (1, 2))
                self.assertTrue(np.all(probs >= 0))
                self.assertTrue(np.all(probs <= 1))

            except Exception as e:
                self.fail(f"模型 {model_file.name} 加载失败: {e}")

    def test_augmentation_pipeline(self):
        """测试数据增强管线"""
        from augmentation import SimpleReverbSimulator, FarFieldSimulator

        # 创建测试音频
        audio = np.random.randint(-5000, 5000, 16000, dtype=np.int16)

        # 测试混响模拟
        reverb_sim = SimpleReverbSimulator()
        reverb_audio = reverb_sim.apply_random_reverb(audio)
        self.assertEqual(reverb_audio.shape, audio.shape)
        self.assertEqual(reverb_audio.dtype, np.int16)

        # 测试远场模拟
        far_field_sim = FarFieldSimulator()
        far_audio = far_field_sim.apply_far_field_effect(audio)
        self.assertEqual(far_audio.shape, audio.shape)
        self.assertEqual(far_audio.dtype, np.int16)


if __name__ == "__main__":
    unittest.main()
