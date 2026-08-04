"""KwsWakeWord 引擎测试（真实模型 + 仓库现有样本）。

测试 seam：`WakeWordEngine.process()` 接口 + 引擎工厂（issue #234 Testing Decisions）。
依赖真实模型文件的用例沿用仓库惯例：模型缺失时自动跳过。
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from embodied_agent.speech.engines.base import WakeWordEngine, create_wake_word_engine
from embodied_agent.speech.engines.kws_wakeup import KwsWakeWord

REPO_ROOT = Path(__file__).resolve().parents[2]
KWS_MODEL_DIR = REPO_ROOT / "kws" / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
KEYWORDS_FILE = REPO_ROOT / "kws" / "keywords_xiaoju.txt"
TRAIN_DATA = REPO_ROOT / "openWakeWord" / "train_data"

pytestmark = pytest.mark.skipif(
    not (KWS_MODEL_DIR / "encoder-epoch-12-avg-2-chunk-16-left-64.onnx").exists(),
    reason="KWS model not available",
)

CHUNK = 1600  # 100ms @ 16kHz，与 bridge 分片一致

# 这两个文件经人工确认实际含唤醒词/同音词，属负样本标注错误，误触发判定中排除（issue #234）
_MISLABELED_NEGATIVES = {"录音 (34).wav", "录音 (60).wav"}


def _make_engine(**kwargs: object) -> KwsWakeWord:
    return KwsWakeWord(
        model_dir=KWS_MODEL_DIR,
        keywords_file=KEYWORDS_FILE,
        threshold=float(kwargs.pop("threshold", 0.4)),
        **kwargs,
    )


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as f:
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
        return pcm, f.getframerate()


def _feed_wav(engine: KwsWakeWord, path: Path) -> list[int]:
    """把 wav 切成 1600 样本块喂给引擎，返回每次 process 的结果。"""
    pcm, sr = _read_wav(path)
    assert sr == 16000, f"样本采样率应为 16k: {path}"
    results: list[int] = []
    for i in range(0, len(pcm) - CHUNK + 1, CHUNK):
        results.append(engine.process(pcm[i : i + CHUNK]))
    return results


class TestKwsWakeWordInterface:
    """验证 KwsWakeWord 实现 WakeWordEngine 接口。"""

    def test_is_wakeword_engine(self) -> None:
        engine = _make_engine()
        assert isinstance(engine, WakeWordEngine)
        assert engine.sample_rate == 16000
        assert engine.frame_length == 1600

    def test_silence_does_not_trigger(self) -> None:
        engine = _make_engine()
        for _ in range(20):
            assert engine.process(np.zeros(CHUNK, dtype=np.int16)) == -1

    def test_model_missing_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="model file missing"):
            KwsWakeWord(model_dir=tmp_path, keywords_file=KEYWORDS_FILE)


class TestKwsDetection:
    """验证真实样本上的命中与误触发行为。"""

    def test_detects_all_positive_samples(self) -> None:
        engine = _make_engine()
        positives = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))
        assert len(positives) == 11
        missed = []
        for path in positives:
            engine.reset()
            if 0 not in _feed_wav(engine, path):
                missed.append(path.name)
        assert missed == []

    def test_no_trigger_on_clean_negatives(self) -> None:
        engine = _make_engine()
        negatives = sorted((TRAIN_DATA / "wav_quiet").glob("*.wav"))
        negatives += sorted(
            p
            for p in (TRAIN_DATA / "wav_negative").glob("*.wav")
            if p.name not in _MISLABELED_NEGATIVES
        )
        triggered = []
        for path in negatives:
            engine.reset()
            if 0 in _feed_wav(engine, path):
                triggered.append(path.name)
        assert triggered == []

    def test_cooldown_prevents_rapid_retrigger(self) -> None:
        engine = _make_engine(cooldown_chunks=10)
        path = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))[0]
        results = _feed_wav(engine, path)
        assert 0 in results
        # 命中后的冷却期内不再触发
        for _ in range(10):
            assert engine.process(np.zeros(CHUNK, dtype=np.int16)) == -1

    def test_reset_allows_redetection(self) -> None:
        engine = _make_engine()
        path = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))[0]
        assert 0 in _feed_wav(engine, path)
        engine.reset()
        assert 0 in _feed_wav(engine, path)

    def test_high_threshold_suppresses_detection(self) -> None:
        # spike 阈值扫描：0.9 下正样本 0/11
        engine = _make_engine(threshold=0.9)
        path = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))[0]
        assert 0 not in _feed_wav(engine, path)


class TestFactory:
    """验证引擎工厂。"""

    def test_factory_kws(self) -> None:
        engine = create_wake_word_engine(
            engine="kws",
            keyword_model_path=KEYWORDS_FILE,
            kws_model_dir=KWS_MODEL_DIR,
            kws_keywords_file=KEYWORDS_FILE,
            kws_threshold=0.4,
            kws_num_threads=2,
        )
        assert isinstance(engine, KwsWakeWord)

    def test_unsupported_engine_raises(self) -> None:
        with pytest.raises(ValueError, match="unsupported"):
            create_wake_word_engine(engine="nonexistent", keyword_model_path="fake.table")
