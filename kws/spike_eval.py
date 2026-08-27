# SPDX-License-Identifier: Apache-2.0
"""KWS spike: 评估「小具同学」中文唤醒词在现有样本上的命中率与误触发率。

用法：uv run --no-sync python kws/spike_eval.py
"""

from __future__ import annotations

import sys
import time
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

# 拼音分解格式见官方示例 create_stream("y ǎn y uán @演员")
KEYWORD = "x iǎo j ù t óng x ué @小具同学"
KEYWORD_FILE = Path(__file__).resolve().parent / "keywords_xiaoju.txt"

MAX_NEG_SECONDS = 600  # 单个负样本文件最多扫描 10 分钟，控制 spike 时长


def read_wave(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path)) as f:
        assert f.getnchannels() == 1, f"非单声道: {path}"
        assert f.getsampwidth() == 2, f"非 16bit: {path}"
        n = f.getnframes()
        samples = np.frombuffer(f.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
        return samples, f.getframerate()


def make_spotter() -> sherpa_onnx.KeywordSpotter:
    encoder, decoder, joiner = kws_model_files()
    return sherpa_onnx.KeywordSpotter(
        tokens=str(MODEL_DIR / "tokens.txt"),
        encoder=str(MODEL_DIR / encoder),
        decoder=str(MODEL_DIR / decoder),
        joiner=str(MODEL_DIR / joiner),
        num_threads=2,
        keywords_file=str(KEYWORD_FILE),
        provider="cpu",
    )


def scan(samples: np.ndarray, sample_rate: int, spotter: sherpa_onnx.KeywordSpotter) -> list[str]:
    """扫描一段音频，返回命中的关键词列表；命中后 reset 继续扫描。"""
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
    return hits


def scan_file(
    path: Path, spotter: sherpa_onnx.KeywordSpotter, max_seconds: float | None = None
) -> tuple[list[str], float, float]:
    """返回 (命中列表, 音频时长秒, 处理耗时秒)。"""
    samples, sample_rate = read_wave(path)
    if max_seconds is not None:
        samples = samples[: int(max_seconds * sample_rate)]
    t0 = time.perf_counter()
    hits = scan(samples, sample_rate, spotter)
    elapsed = time.perf_counter() - t0
    return hits, len(samples) / sample_rate, elapsed


def run_positives(spotter: sherpa_onnx.KeywordSpotter) -> None:
    pos_files = sorted((TRAIN_DATA / "wav").glob("小具同学*.wav"))
    print(f"== 正样本（明确含「小具同学」）: {len(pos_files)} 个 ==")
    hits = 0
    for p in pos_files:
        det, dur, elapsed = scan_file(p, spotter)
        ok = "HIT " if det else "MISS"
        print(f"  [{ok}] {p.name}  dur={dur:6.1f}s  hits={det}  proc={elapsed:.2f}s")
        hits += bool(det)
    print(f"  命中率: {hits}/{len(pos_files)} = {hits / len(pos_files):.0%}")


def run_negatives(spotter: sherpa_onnx.KeywordSpotter) -> None:
    groups = [
        ("负样本-自有", TRAIN_DATA / "wav_negative"),
        ("负样本-静音/底噪", TRAIN_DATA / "wav_quiet"),
        ("普通话对话语料", TRAIN_DATA / "Mandarin_Chinese_Conversational_Speech_Corpus" / "WAV"),
    ]
    for label, d in groups:
        files = sorted(d.glob("*.wav"))
        total_dur = 0.0
        triggers = 0
        trig_files = []
        for p in files:
            det, dur, elapsed = scan_file(p, spotter, max_seconds=MAX_NEG_SECONDS)
            total_dur += dur
            if det:
                triggers += len(det)
                trig_files.append((p.name, det, round(dur, 1)))
            print(f"  scan {p.name}: dur={dur:8.1f}s triggers={len(det)} proc={elapsed:.1f}s")
        print(
            f"== {label}: {len(files)} 文件, 扫描 {total_dur / 60:.1f} 分钟, "
            f"误触发 {triggers} 次 = {triggers / (total_dur / 3600):.1f} 次/小时 =="
        )
        for name, det, dur in trig_files:
            print(f"    !! {name} (dur={dur}s): {det}")


def main() -> None:
    KEYWORD_FILE.write_text(KEYWORD + "\n", encoding="utf-8")
    spotter = make_spotter()
    print(f"模型: {MODEL_DIR.name}")
    print(f"关键词: {KEYWORD}")
    run_positives(spotter)
    print()
    run_negatives(spotter)


if __name__ == "__main__":
    main()
