"""OwwWakeWord 引擎单元测试。"""

from __future__ import annotations

import pickle
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from embodied_agent.speech.engines.base import WakeWordEngine, create_wake_word_engine


@pytest.fixture()
def mock_models(tmp_path: Path):
    """创建 mock 模型文件用于测试。"""
    model_dir = tmp_path / "models"
    model_dir.mkdir()

    (model_dir / "melspectrogram.onnx").write_bytes(b"fake")
    (model_dir / "embedding_model.onnx").write_bytes(b"fake")

    # 训练一个真实的简单分类器（1536 维输入 = 16 帧 x 96）
    rng = np.random.default_rng(42)
    X = rng.standard_normal((20, 1536)).astype(np.float32)  # noqa: N806  # ML 惯例：特征矩阵 X 大写、标签 y 小写
    y = np.array([1] * 10 + [0] * 10)
    clf = make_pipeline(StandardScaler(), LogisticRegression(max_iter=100))
    clf.fit(X, y)

    classifier_path = tmp_path / "xiaoju_wakeword.pkl"
    with open(classifier_path, "wb") as f:
        pickle.dump({"model": clf, "n_feature_frames": 16}, f)

    return model_dir, classifier_path


def _make_engine(model_dir, classifier_path, **kwargs):
    """创建 mock 了 ONNX 推理的 OwwWakeWord 实例。"""
    from embodied_agent.speech.engines.oww_wakeup import OwwWakeWord

    with patch("embodied_agent.speech.engines.oww_wakeup.ort") as mock_ort:
        mock_session = MagicMock()
        mock_session.run.return_value = [np.random.rand(10, 32).astype(np.float32)]
        mock_ort.InferenceSession.return_value = mock_session
        return OwwWakeWord(model_dir=model_dir, classifier_path=classifier_path, **kwargs)


class TestOwwWakeWordInterface:
    """验证 OwwWakeWord 实现 WakeWordEngine 接口。"""

    def test_is_wakeword_engine(self, mock_models):
        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path)
        assert isinstance(engine, WakeWordEngine)
        assert engine.sample_rate == 16000
        assert engine.frame_length == 1600

    def test_process_returns_int(self, mock_models):
        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path)
        pcm = np.zeros(1600, dtype=np.int16)
        result = engine.process(pcm)
        assert isinstance(result, (int, np.integer))
        assert result in (-1, 0)

    def test_reset_clears_state(self, mock_models):
        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path)
        pcm = np.random.randint(-1000, 1000, 1600, dtype=np.int16)
        engine.process(pcm)
        engine.reset()
        assert len(engine._audio_buf) == 0
        assert len(engine._emb_buf) == 0


class TestOwwDetection:
    """验证检测逻辑。"""

    def test_detection_triggers_on_high_prob(self, mock_models):
        from embodied_agent.speech.engines.oww_wakeup import N_FEATURE_FRAMES

        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path, threshold=0.5)

        # 手动填充 embedding 缓冲到满
        for _ in range(N_FEATURE_FRAMES):
            engine._emb_buf.append(np.random.rand(96).astype(np.float32))

        # mock 分类器返回高概率
        mock_clf = MagicMock()
        mock_clf.predict_proba.return_value = np.array([[0.1, 0.9]])
        engine._clf = mock_clf

        result = engine.process(np.zeros(100, dtype=np.int16))
        assert result == 0

    def test_no_detection_on_low_prob(self, mock_models):
        from embodied_agent.speech.engines.oww_wakeup import N_FEATURE_FRAMES

        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path, threshold=0.6)

        for _ in range(N_FEATURE_FRAMES):
            engine._emb_buf.append(np.random.rand(96).astype(np.float32))

        mock_clf = MagicMock()
        mock_clf.predict_proba.return_value = np.array([[0.8, 0.2]])
        engine._clf = mock_clf

        result = engine.process(np.zeros(100, dtype=np.int16))
        assert result == -1

    def test_cooldown_prevents_rapid_retrigger(self, mock_models):
        from embodied_agent.speech.engines.oww_wakeup import N_FEATURE_FRAMES

        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path, threshold=0.5, cooldown_chunks=5)

        for _ in range(N_FEATURE_FRAMES):
            engine._emb_buf.append(np.random.rand(96).astype(np.float32))

        mock_clf = MagicMock()
        mock_clf.predict_proba.return_value = np.array([[0.1, 0.9]])
        engine._clf = mock_clf

        result1 = engine.process(np.zeros(100, dtype=np.int16))
        assert result1 == 0

        # 冷却期内不触发
        for _ in range(N_FEATURE_FRAMES):
            engine._emb_buf.append(np.random.rand(96).astype(np.float32))
        result2 = engine.process(np.zeros(100, dtype=np.int16))
        assert result2 == -1


class TestFactory:
    """验证工厂函数。"""

    def test_create_oww_engine(self, mock_models):
        model_dir, classifier_path = mock_models
        engine = _make_engine(model_dir, classifier_path)
        assert isinstance(engine, WakeWordEngine)

    def test_factory_oww(self, mock_models):
        model_dir, classifier_path = mock_models
        with patch("embodied_agent.speech.engines.oww_wakeup.ort") as mock_ort:
            mock_session = MagicMock()
            mock_session.run.return_value = [np.random.rand(10, 32).astype(np.float32)]
            mock_ort.InferenceSession.return_value = mock_session
            engine = create_wake_word_engine(
                engine="oww",
                keyword_model_path=classifier_path,
                oww_model_dir=model_dir,
                oww_classifier_path=classifier_path,
                oww_threshold=0.7,
            )
        assert isinstance(engine, WakeWordEngine)

    def test_unsupported_engine_raises(self):
        with pytest.raises(ValueError, match="unsupported"):
            create_wake_word_engine(engine="nonexistent", keyword_model_path="fake.table")
