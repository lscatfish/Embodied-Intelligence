# SPDX-License-Identifier: Apache-2.0
"""阈值扫描：在正样本 100% 命中与自建负样本 0 误触发之间找 keywords_threshold。"""

from __future__ import annotations

import sys
import wave
from pathlib import Path

import numpy as np

# 自包含引导：脚本位于 kws/ 下，需把仓库 src/ 加入 sys.path 才能 import 产品引擎。
# DLL 预加载（Windows onnxruntime 冲突规避）随 kws_wakeup 模块导入自动完成。
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import sherpa_onnx  # noqa: E402

from embodied_agent.speech.engines.kws_wakeup import KWS_MODEL_DIR_NAME, kws_model_files  # noqa: E402

MODEL_DIR = Path(__file__).resolve().parent / KWS_MODEL_DIR_NAME
TRAIN_DATA = Path(__file__).resolve().parents[1] / "kws" / "train_data"
KEYWORD_FILE = Path(__file__).resolve().parent / "keywords_xiaoju.txt"


def read_wave(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as f:
        n = f.getnframes()
        samples = np.frombuffer(f.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        return samples, f.getframerate()


def scan_file(path: Path, spotter) -> tuple[list[str], float]:
    samples, sample_rate = read_wave(path)
    s = spotter.create_stream()
    s.accept_waveform(sample_rate, samples)
    s.accept_waveform(sample_rate, np.zeros(int(0.66 * sample_rate), dtype=np.float32))
    s.input_finished()
    hits: list[str] = []
    while spotter.is_ready(s):
        spotter.decode_stream(s)
        r = spotter.get_result(s)
        if r:
            hits.append(r)
            spotter.reset_stream(s)
    return hits, len(samples) / sample_rate


def build(threshold: float):
    encoder, decoder, joiner = kws_model_files()
    return sherpa_onnx.KeywordSpotter(
        tokens=str(MODEL_DIR / "tokens.txt"),
        encoder=str(MODEL_DIR / encoder),
        decoder=str(MODEL_DIR / decoder),
        joiner=str(MODEL_DIR / joiner),
        num_threads=2,
        keywords_file=str(KEYWORD_FILE),
        keywords_threshold=threshold,
        provider="cpu",
    )


def main() -> None:
    pos = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))
    neg = sorted((TRAIN_DATA / "wav_negative").glob("*.wav"))
    for th in (0.2, 0.3, 0.4, 0.5, 0.6):
        sp = build(th)
        hit, missed = 0, []
        for p in pos:
            hits, _ = scan_file(p, sp)
            if hits:
                hit += 1
            else:
                missed.append(p.name)
        trig = []
        for n in neg:
            hits, dur = scan_file(n, sp)
            if hits:
                trig.append((n.name, round(dur, 1), hits))
        print(f"threshold={th}: 正样本 {hit}/{len(pos)}，漏检 {missed}，自有负样本误触发 {len(trig)} 个")
        for name, dur, hits in trig:
            print(f"    !! {name} (dur={dur}s): {hits}")


if __name__ == "__main__":
    main()
