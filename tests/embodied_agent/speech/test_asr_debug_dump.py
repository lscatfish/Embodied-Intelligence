# SPDX-License-Identifier: Apache-2.0
"""ASR 调试音频转储测试（issue #237 取证开关）。

dump_asr_debug_wav 把喂给 ASR 的 VAD 段写成标准 16bit 单声道 wav，
供盒子乱码排查时回放确切输入（PC 与盒子分别解码对比）。
"""

from __future__ import annotations

import wave

import numpy as np

from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.pc.pc_service import dump_asr_debug_wav


def test_debug_dump_dir_default_off():
    """默认关闭：不设环境变量时 debug_dump_dir 为 None。"""
    config = SpeechConfig(_env_file=None)
    assert config.debug_dump_dir is None


def test_dump_asr_debug_wav_roundtrip(tmp_path):
    sr = 16000
    audio = (np.sin(np.arange(sr // 2) * 0.01) * 0.5).astype(np.float32)
    path = dump_asr_debug_wav(tmp_path / "dump", audio, sr)
    assert path.exists()
    assert path.name.startswith("asr_dump_")
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == sr
        pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
    assert len(pcm) == len(audio)
    restored = pcm.astype(np.float32) / 32768.0
    assert np.max(np.abs(restored - audio)) < 1e-3


def test_dump_asr_debug_wav_clips_over_range(tmp_path):
    """超界样本截断到 [-1, 1]，不产生环绕失真。"""
    audio = np.array([-2.0, -1.0, 0.0, 1.0, 2.0], dtype=np.float32)
    path = dump_asr_debug_wav(tmp_path, audio, 16000)
    with wave.open(str(path), "rb") as handle:
        pcm = np.frombuffer(handle.readframes(handle.getnframes()), dtype=np.int16)
    assert pcm[0] == pcm[1]  # -2.0 截断为 -1.0
    assert pcm[3] == pcm[4]  # 2.0 截断为 1.0
