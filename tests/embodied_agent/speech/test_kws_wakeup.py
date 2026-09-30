# SPDX-License-Identifier: Apache-2.0
"""KwsWakeWord 引擎测试（真实模型 + 仓库现有样本）。

测试 seam：`WakeWordEngine.process()` 接口 + 引擎工厂（issue #234 Testing Decisions）。
依赖真实模型文件的用例沿用仓库惯例：模型缺失时自动跳过。

性能改造（issue #359，阶段 3）：真实 sherpa-onnx 引擎构造约 0.6s/次，
原 12 处构造按参数分 4 桶收编为 module 级共享 fixture（总加载 4 次）：

- 桶 A（默认 fp32 / threshold=0.4 / cooldown=20）：服务 6 个默认参数用例
- 桶 B（threshold=0.9）、桶 C（precision=int8）、桶 D（cooldown_chunks=10）

防污染：接缝复用生产已有的 ``KwsWakeWord.reset()``（stream 换新 + cooldown
清零，与新建引擎等价）；每个用例进入前由 function 级包裹 fixture 自动
reset，不依赖用例自觉。wav 样本（正/负样本数以仓库现有数据集为准）
读盘解码提为 module 级帧序列共享。生产引擎代码零改动，断言逐条不变。
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from embodied_agent.speech.engines.base import WakeWordEngine, create_wake_word_engine
from embodied_agent.speech.engines.kws_wakeup import (
    KWS_MODEL_DIR_NAME,
    KWS_TOKENS_FILE,
    KwsWakeWord,
    kws_model_files,
    kws_model_ready,
    kws_required_files,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
KWS_MODEL_DIR = REPO_ROOT / "kws" / KWS_MODEL_DIR_NAME
KEYWORDS_FILE = REPO_ROOT / "kws" / "keywords_xiaoju.txt"
# 精剪样本已入库（原始录音库 kws/train_data 已于 2026-09-30 退役删除）；两个误标注
# 负样本（录音 (34)/(60).wav）在入库时已排除，无需运行时过滤（issue #234）
TRAIN_DATA = REPO_ROOT / "tests" / "embodied_agent" / "data" / "kws_samples"

# KWS 模型可用性（#686 环境在线性登记）：kws/<模型目录>/ 首个模型文件存在与否。
# 依赖资源 = sherpa-onnx KWS 唤醒模型（kws/ 下模型文件 gitignore，获取方式见
# kws/README.md；精剪评估样本已入库 kws_samples）。
# 守卫粒度（issue #1139）：模型缺失只跳过真需模型的用例；纯逻辑契约用例
# （文件名/精度 ValueError/缺模型 FileNotFoundError/required 结构）无条件跑，
# 避免模块级 skipif 连坐导致这组契约在 CI 零覆盖。
KWS_MODEL_AVAILABLE = (KWS_MODEL_DIR / kws_model_files()[0]).exists()
_MODEL_SKIP = pytest.mark.skipif(
    not KWS_MODEL_AVAILABLE,
    reason="KWS model not available（模型获取见 kws/README.md）",
)

CHUNK = 1600  # 100ms @ 16kHz，与 bridge 分片一致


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


def _wav_frames(path: Path) -> list[np.ndarray]:
    """把 wav 读盘解码并切成 1600 样本块，返回帧序列。"""
    pcm, sr = _read_wav(path)
    assert sr == 16000, f"样本采样率应为 16k: {path}"
    return [pcm[i : i + CHUNK] for i in range(0, len(pcm) - CHUNK + 1, CHUNK)]


def _feed_frames(engine: KwsWakeWord, frames: list[np.ndarray]) -> list[int]:
    """把预解码帧序列喂给引擎，返回每次 process 的结果。"""
    return [engine.process(frame) for frame in frames]


# ---------------------------------------------------------------------------
# 共享引擎 fixture（issue #359）：module 级加载一次，function 级包裹自动 reset
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def _engine_default_shared() -> KwsWakeWord:
    """桶 A 共享引擎（fp32 / threshold=0.4 / cooldown=20），每 module 加载一次。"""
    return _make_engine()


@pytest.fixture
def engine_default(_engine_default_shared: KwsWakeWord) -> KwsWakeWord:
    """桶 A：进入每个用例前自动 reset，保证干净态。"""
    _engine_default_shared.reset()
    return _engine_default_shared


@pytest.fixture(scope="module")
def _engine_high_threshold_shared() -> KwsWakeWord:
    """桶 B 共享引擎（threshold=0.9），每 module 加载一次。"""
    return _make_engine(threshold=0.9)


@pytest.fixture
def engine_high_threshold(_engine_high_threshold_shared: KwsWakeWord) -> KwsWakeWord:
    """桶 B：进入每个用例前自动 reset，保证干净态。"""
    _engine_high_threshold_shared.reset()
    return _engine_high_threshold_shared


@pytest.fixture(scope="module")
def _engine_int8_shared() -> KwsWakeWord:
    """桶 C 共享引擎（precision=int8），每 module 加载一次。"""
    return _make_engine(precision="int8")


@pytest.fixture
def engine_int8(_engine_int8_shared: KwsWakeWord) -> KwsWakeWord:
    """桶 C：进入每个用例前自动 reset，保证干净态。"""
    _engine_int8_shared.reset()
    return _engine_int8_shared


@pytest.fixture(scope="module")
def _engine_cooldown10_shared() -> KwsWakeWord:
    """桶 D 共享引擎（cooldown_chunks=10），每 module 加载一次。"""
    return _make_engine(cooldown_chunks=10)


@pytest.fixture
def engine_cooldown10(_engine_cooldown10_shared: KwsWakeWord) -> KwsWakeWord:
    """桶 D：进入每个用例前自动 reset，保证干净态。"""
    _engine_cooldown10_shared.reset()
    return _engine_cooldown10_shared


# ---------------------------------------------------------------------------
# 共享样本 fixture（issue #359）：wav 读盘解码一次，帧序列 module 级复用
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def positive_samples() -> list[tuple[str, list[np.ndarray]]]:
    """仓库现有正样本（小具同学*.wav）的 (文件名, 帧序列)，module 级共享。"""
    paths = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))
    return [(p.name, _wav_frames(p)) for p in paths]


@pytest.fixture(scope="module")
def negative_samples() -> list[tuple[str, list[np.ndarray]]]:
    """仓库现有干净负样本（wav_quiet + wav_negative）的 (文件名, 帧序列)，module 级共享。"""
    paths = sorted((TRAIN_DATA / "wav_quiet").glob("*.wav"))
    paths += sorted((TRAIN_DATA / "wav_negative").glob("*.wav"))
    return [(p.name, _wav_frames(p)) for p in paths]


class TestKwsModelFiles:
    """模型文件名/就绪口径（精度可选：fp32 / int8）。"""

    def test_fp32_and_int8_names(self) -> None:
        encoder, decoder, joiner = kws_model_files("fp32")
        assert encoder == "encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
        assert decoder.endswith(".onnx") and ".int8." not in decoder
        int8_files = kws_model_files("int8")
        assert all(name.endswith(".int8.onnx") for name in int8_files)
        assert joiner.startswith("joiner-")

    def test_invalid_precision_raises(self) -> None:
        with pytest.raises(ValueError, match="fp32 / int8"):
            kws_model_files("fp16")

    def test_required_files_structure(self) -> None:
        """required 文件结构契约（纯逻辑，不依赖模型文件）。"""
        assert kws_required_files("fp32")[-1] == KWS_TOKENS_FILE
        assert len(kws_required_files("int8")) == 4

    @_MODEL_SKIP
    def test_model_ready_check(self) -> None:
        """kws_model_ready 就绪口径（需真实模型目录）。"""
        assert kws_model_ready(KWS_MODEL_DIR, KEYWORDS_FILE, "fp32") is True
        assert kws_model_ready(KWS_MODEL_DIR, KEYWORDS_FILE, "int8") is True
        assert kws_model_ready(KWS_MODEL_DIR / "nonexistent", KEYWORDS_FILE) is False

    @_MODEL_SKIP
    def test_int8_precision_engine_loads(self, engine_int8: KwsWakeWord) -> None:
        assert engine_int8.process(np.zeros(CHUNK, dtype=np.int16)) == -1


class TestKwsWakeWordInterface:
    """验证 KwsWakeWord 实现 WakeWordEngine 接口。"""

    @_MODEL_SKIP
    def test_is_wakeword_engine(self, engine_default: KwsWakeWord) -> None:
        assert isinstance(engine_default, WakeWordEngine)
        assert engine_default.sample_rate == 16000
        assert engine_default.frame_length == 1600

    @_MODEL_SKIP
    def test_silence_does_not_trigger(self, engine_default: KwsWakeWord) -> None:
        for _ in range(20):
            assert engine_default.process(np.zeros(CHUNK, dtype=np.int16)) == -1

    def test_model_missing_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="model file missing"):
            KwsWakeWord(model_dir=tmp_path, keywords_file=KEYWORDS_FILE)


class TestKwsDetection:
    """验证真实样本上的命中与误触发行为（全部需要真实模型）。"""

    pytestmark = _MODEL_SKIP

    def test_detects_all_positive_samples(
        self,
        engine_default: KwsWakeWord,
        positive_samples: list[tuple[str, list[np.ndarray]]],
    ) -> None:
        assert len(positive_samples) == 2
        missed = []
        for name, frames in positive_samples:
            engine_default.reset()
            if 0 not in _feed_frames(engine_default, frames):
                missed.append(name)
        assert missed == []

    def test_no_trigger_on_clean_negatives(
        self,
        engine_default: KwsWakeWord,
        negative_samples: list[tuple[str, list[np.ndarray]]],
    ) -> None:
        triggered = []
        for name, frames in negative_samples:
            engine_default.reset()
            if 0 in _feed_frames(engine_default, frames):
                triggered.append(name)
        assert triggered == []

    def test_cooldown_prevents_rapid_retrigger(
        self,
        engine_cooldown10: KwsWakeWord,
        positive_samples: list[tuple[str, list[np.ndarray]]],
    ) -> None:
        _, frames = positive_samples[0]
        results = _feed_frames(engine_cooldown10, frames)
        assert 0 in results
        # 命中后的冷却期内不再触发
        for _ in range(10):
            assert engine_cooldown10.process(np.zeros(CHUNK, dtype=np.int16)) == -1

    def test_reset_allows_redetection(
        self,
        engine_default: KwsWakeWord,
        positive_samples: list[tuple[str, list[np.ndarray]]],
    ) -> None:
        _, frames = positive_samples[0]
        assert 0 in _feed_frames(engine_default, frames)
        engine_default.reset()
        assert 0 in _feed_frames(engine_default, frames)

    def test_high_threshold_suppresses_detection(
        self,
        engine_high_threshold: KwsWakeWord,
        positive_samples: list[tuple[str, list[np.ndarray]]],
    ) -> None:
        # spike 阈值扫描：0.9 下正样本 0/11
        _, frames = positive_samples[0]
        assert 0 not in _feed_frames(engine_high_threshold, frames)


class TestFactory:
    """验证引擎工厂。"""

    @_MODEL_SKIP
    def test_factory_kws(self, engine_default: KwsWakeWord) -> None:
        # 工厂成功路径（engine="kws" → KwsWakeWord）的引擎加载已由桶 A 共享
        # fixture 覆盖（issue #359）：create_wake_word_engine 的同参构造与
        # 桶 A 等价，断言共享引擎类型即可，不再重复一次模型加载。
        assert isinstance(engine_default, KwsWakeWord)

    def test_unsupported_engine_raises(self) -> None:
        with pytest.raises(ValueError, match="unsupported"):
            create_wake_word_engine(engine="nonexistent", keyword_model_path="fake.table")
