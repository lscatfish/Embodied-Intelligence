"""
模型测试

测试神经网络分类器的功能。
"""

import unittest
import numpy as np
from pathlib import Path
import sys

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from models.neural_classifier import WakeWordClassifier, create_classifier, MLPClassifier, CNN1DClassifier


class TestNeuralClassifier(unittest.TestCase):
    """测试神经网络分类器"""

    def setUp(self):
        """设置测试环境"""
        self.input_dim = 1536
        self.n_frames = 16
        self.n_features = 96
        self.device = "cpu"

    def test_mlp_classifier_creation(self):
        """测试 MLP 分类器创建"""
        classifier = create_classifier(
            model_type="mlp",
            input_dim=self.input_dim,
            device=self.device,
        )
        self.assertIsNotNone(classifier)
        self.assertEqual(classifier.model_type, "mlp")
        self.assertIsInstance(classifier.model, MLPClassifier)

    def test_cnn1d_classifier_creation(self):
        """测试 1D-CNN 分类器创建"""
        classifier = create_classifier(
            model_type="cnn1d",
            n_frames=self.n_frames,
            n_features=self.n_features,
            device=self.device,
        )
        self.assertIsNotNone(classifier)
        self.assertEqual(classifier.model_type, "cnn1d")
        self.assertIsInstance(classifier.model, CNN1DClassifier)

    def test_mlp_forward_pass(self):
        """测试 MLP 前向传播"""
        classifier = create_classifier(
            model_type="mlp",
            input_dim=self.input_dim,
            device=self.device,
        )

        # 创建随机输入
        X = np.random.randn(10, self.input_dim).astype(np.float32)

        # 前向传播
        import torch
        X_tensor = torch.FloatTensor(X)
        output = classifier.model(X_tensor)

        # 检查输出形状
        self.assertEqual(output.shape, (10,))

    def test_cnn1d_forward_pass(self):
        """测试 1D-CNN 前向传播"""
        classifier = create_classifier(
            model_type="cnn1d",
            n_frames=self.n_frames,
            n_features=self.n_features,
            device=self.device,
        )

        # 创建随机输入
        X = np.random.randn(10, self.input_dim).astype(np.float32)

        # 前向传播
        import torch
        X_tensor = torch.FloatTensor(X)
        output = classifier.model(X_tensor)

        # 检查输出形状
        self.assertEqual(output.shape, (10,))

    def test_predict_proba(self):
        """测试概率预测"""
        classifier = create_classifier(
            model_type="mlp",
            input_dim=self.input_dim,
            device=self.device,
        )

        # 创建随机输入
        X = np.random.randn(10, self.input_dim).astype(np.float32)

        # 预测概率
        probs = classifier.predict_proba(X)

        # 检查输出形状
        self.assertEqual(probs.shape, (10, 2))

        # 检查概率范围
        self.assertTrue(np.all(probs >= 0))
        self.assertTrue(np.all(probs <= 1))

        # 检查概率和为 1
        self.assertTrue(np.allclose(probs.sum(axis=1), 1.0))

    def test_fit(self):
        """测试模型训练"""
        classifier = create_classifier(
            model_type="mlp",
            input_dim=self.input_dim,
            device=self.device,
        )

        # 创建随机训练数据
        X_train = np.random.randn(100, self.input_dim).astype(np.float32)
        y_train = np.random.randint(0, 2, 100)

        # 训练模型
        classifier.fit(
            X_train,
            y_train,
            epochs=2,
            batch_size=32,
            verbose=False,
        )

        # 检查模型是否已训练
        self.assertIsNotNone(classifier.scaler)

        # 预测
        y_pred = classifier.predict(X_train)
        self.assertEqual(y_pred.shape, (100,))

    def test_save_and_load(self):
        """测试模型保存和加载"""
        import tempfile
        import os

        classifier = create_classifier(
            model_type="mlp",
            input_dim=self.input_dim,
            device=self.device,
        )

        # 创建随机训练数据
        X_train = np.random.randn(100, self.input_dim).astype(np.float32)
        y_train = np.random.randint(0, 2, 100)

        # 训练模型
        classifier.fit(
            X_train,
            y_train,
            epochs=2,
            batch_size=32,
            verbose=False,
        )

        # 保存模型
        with tempfile.TemporaryDirectory() as tmpdir:
            model_path = Path(tmpdir) / "test_model.pkl"
            classifier.save(model_path)

            # 检查文件是否存在
            self.assertTrue(model_path.exists())

            # 加载模型
            loaded_classifier = WakeWordClassifier.load(model_path, device=self.device)

            # 检查模型类型
            self.assertEqual(loaded_classifier.model_type, "mlp")

            # 预测
            X_test = np.random.randn(10, self.input_dim).astype(np.float32)
            probs_original = classifier.predict_proba(X_test)
            probs_loaded = loaded_classifier.predict_proba(X_test)

            # 检查预测结果是否一致
            self.assertTrue(np.allclose(probs_original, probs_loaded, atol=1e-5))


class TestModelManager(unittest.TestCase):
    """测试模型管理器"""

    def setUp(self):
        """设置测试环境"""
        import tempfile
        self.temp_dir = tempfile.TemporaryDirectory()
        self.model_dir = Path(self.temp_dir.name)

    def tearDown(self):
        """清理测试环境"""
        self.temp_dir.cleanup()

    def test_model_manager_creation(self):
        """测试模型管理器创建"""
        from models.model_manager import ModelManager

        manager = ModelManager(self.model_dir)
        self.assertIsNotNone(manager)
        self.assertTrue(self.model_dir.exists())

    def test_save_and_load_model(self):
        """测试保存和加载模型"""
        from models.model_manager import ModelManager

        manager = ModelManager(self.model_dir)

        # 创建简单模型
        classifier = create_classifier(
            model_type="mlp",
            input_dim=1536,
            device="cpu",
        )

        # 保存模型
        metadata = {"test": "data"}
        version = manager.save_model(classifier, metadata, version="test_v1")

        # 检查版本
        self.assertEqual(version, "test_v1")

        # 加载模型
        loaded_model = manager.load_model(version="test_v1")
        self.assertIsNotNone(loaded_model)

    def test_list_versions(self):
        """测试列出版本"""
        from models.model_manager import ModelManager

        manager = ModelManager(self.model_dir)

        # 保存多个版本
        classifier = create_classifier(
            model_type="mlp",
            input_dim=1536,
            device="cpu",
        )

        manager.save_model(classifier, {}, version="v1")
        manager.save_model(classifier, {}, version="v2")

        # 列出版本
        versions = manager.list_versions()
        self.assertEqual(len(versions), 2)

    def test_delete_version(self):
        """测试删除版本"""
        from models.model_manager import ModelManager

        manager = ModelManager(self.model_dir)

        # 保存模型
        classifier = create_classifier(
            model_type="mlp",
            input_dim=1536,
            device="cpu",
        )
        manager.save_model(classifier, {}, version="test_v1")

        # 删除版本
        manager.delete_version("test_v1")

        # 检查版本是否已删除
        versions = manager.list_versions()
        self.assertEqual(len(versions), 0)


if __name__ == "__main__":
    unittest.main()
