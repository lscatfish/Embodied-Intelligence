"""阈值扫描：在正样本 100% 命中与自建负样本 0 误触发之间找 keywords_threshold。"""
import ctypes
import os
import wave
from pathlib import Path

import numpy as np


def _preload_onnxruntime() -> None:
    if os.name != "nt":
        return
    try:
        import onnxruntime
    except Exception:
        return
    capi = Path(onnxruntime.__file__).resolve().parent / "capi"
    for name in ("onnxruntime.dll", "onnxruntime_providers_shared.dll"):
        dll = capi / name
        if dll.exists():
            try:
                ctypes.WinDLL(str(dll))
            except OSError:
                pass


_preload_onnxruntime()

import sherpa_onnx

MODEL_DIR = Path(__file__).resolve().parent / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
TRAIN_DATA = Path(__file__).resolve().parents[1] / "openWakeWord" / "train_data"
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
    return sherpa_onnx.KeywordSpotter(
        tokens=str(MODEL_DIR / "tokens.txt"),
        encoder=str(MODEL_DIR / "encoder-epoch-12-avg-2-chunk-16-left-64.onnx"),
        decoder=str(MODEL_DIR / "decoder-epoch-12-avg-2-chunk-16-left-64.onnx"),
        joiner=str(MODEL_DIR / "joiner-epoch-12-avg-2-chunk-16-left-64.onnx"),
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