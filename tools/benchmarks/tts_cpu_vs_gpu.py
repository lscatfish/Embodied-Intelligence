# SPDX-License-Identifier: Apache-2.0
"""Benchmark Piper TTS on CPU vs GPU and ASR unload side effects."""

import os
import sys
import time

# Add repo to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def bench_tts(text: str, model_path: str, config_path: str, n: int = 5):
    """Run TTS synthesis n times and return (times, pcm_len)."""
    from embodied_agent.speech.engines.piper_tts import PiperTTS

    tts = PiperTTS(model_path=model_path, config_path=config_path)
    times = []
    for i in range(n):
        t0 = time.perf_counter()
        pcm, sr = tts.synthesize(text)
        t1 = time.perf_counter()
        times.append(t1 - t0)
        if i == 0:
            pcm_len = len(pcm)
    return times, pcm_len, sr


def main():
    from embodied_agent.speech.config import SpeechConfig
    from embodied_agent.speech.engines.piper_tts import PiperTTS
    from embodied_agent.speech.engines.qwen3_asr import Qwen3ASR

    cfg = SpeechConfig()
    model_path = cfg.tts_model_path
    config_path = cfg.tts_config_path or model_path.with_suffix(".onnx.json")
    text = "笔记本电脑、螺丝刀、螺母、齿轮、雨伞和杯子从左到右依次排列在白色背景上。"

    print("=" * 60)
    print("TTS benchmark (piper default = CPU)")
    print("=" * 60)
    times, pcm_len, sr = bench_tts(text, model_path, config_path, n=5)
    print(f"PCM len: {pcm_len}, SR: {sr}")
    print(f"Times: {[f'{t:.3f}s' for t in times]}")
    print(f"Mean: {sum(times) / len(times):.3f}s  Median: {sorted(times)[len(times) // 2]:.3f}s")

    print()
    print("=" * 60)
    print("ASR init -> decode -> unload -> TTS benchmark (reproduce issue)")
    print("=" * 60)
    asr = Qwen3ASR(model_dir=cfg.asr_model_dir, num_threads=cfg.asr_num_threads, provider=cfg.asr_provider)
    t0 = time.perf_counter()
    ok = asr.init_asr_engine()
    t1 = time.perf_counter()
    print(f"ASR init: {t1 - t0:.3f}s  ok={ok}")

    if ok:
        # decode once
        import numpy as np

        dummy = np.zeros(16000, dtype=np.float32)
        t0 = time.perf_counter()
        asr.decode(dummy)
        t1 = time.perf_counter()
        print(f"ASR decode dummy: {t1 - t0:.3f}s")

        # unload
        t0 = time.perf_counter()
        asr.unload()
        t1 = time.perf_counter()
        print(f"ASR unload: {t1 - t0:.3f}s")

        # TTS after unload
        tts = PiperTTS(model_path=model_path, config_path=config_path)
        t0 = time.perf_counter()
        pcm, sr = tts.synthesize(text)
        t1 = time.perf_counter()
        print(f"TTS after ASR unload: {t1 - t0:.3f}s")

    print()
    print("=" * 60)
    print("GPU info")
    print("=" * 60)
    import subprocess

    out = subprocess.run(
        ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    print(f"GPU utilization: {out.stdout.strip()}%")


if __name__ == "__main__":
    main()
