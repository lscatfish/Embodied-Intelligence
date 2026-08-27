# SPDX-License-Identifier: Apache-2.0
"""
"小具同学"唤醒词实时录音测试（sherpa-onnx KWS 版）。

通过麦克风采集音频，实时检测是否有人说了"小具同学"。
检测到唤醒词时打印提示（引擎内置 2 秒冷却，防止重复触发）。

用法（仓库根目录）：
    uv run --no-sync python kws/demo_realtime.py

参数：
    --threshold  检测阈值（默认取 speech/config.py 的 kws_threshold=0.4）
    --device     音频输入设备索引（默认系统默认设备）
    --list-devices  列出所有音频设备
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import sounddevice as sd

# 自包含引导：脚本位于 kws/ 下，需把仓库 src/ 加入 sys.path 才能 import 产品引擎
REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from embodied_agent.speech.config import SpeechConfig  # noqa: E402
from embodied_agent.speech.engines.kws_wakeup import KWS_MODEL_DIR_NAME, KwsWakeWord, kws_model_ready  # noqa: E402

SAMPLE_RATE = 16000
CHUNK_SIZE = 1600  # 100ms @ 16kHz，与引擎 frame_length 一致


def main() -> None:
    parser = argparse.ArgumentParser(description="小具同学唤醒词实时检测（sherpa-onnx KWS）")
    parser.add_argument("--threshold", type=float, default=None, help="检测阈值（默认取 SpeechConfig.kws_threshold）")
    parser.add_argument("--device", type=int, default=None, help="音频输入设备索引")
    parser.add_argument("--list-devices", action="store_true", help="列出音频设备")
    args = parser.parse_args()

    if args.list_devices:
        print(sd.query_devices())
        return

    config = SpeechConfig()
    threshold = args.threshold if args.threshold is not None else config.kws_threshold

    if not kws_model_ready(config.kws_model_dir, config.kws_keywords_file, config.kws_precision):
        print(f"错误：KWS 模型或关键词文件不存在: {config.kws_model_dir}")
        print(f"请先把 {KWS_MODEL_DIR_NAME} 解压到 kws/ 目录")
        return

    engine = KwsWakeWord(
        model_dir=config.kws_model_dir,
        keywords_file=config.kws_keywords_file,
        threshold=threshold,
        num_threads=config.kws_num_threads,
        precision=config.kws_precision,
    )
    print(f"已加载 KWS 模型: {config.kws_model_dir}")
    print(f"关键词文件: {config.kws_keywords_file}")

    detection_count = 0
    print(f"\n{'=' * 50}")
    print("  小具同学 唤醒词检测 Demo（sherpa-onnx KWS）")
    print(f"  阈值: {threshold}")
    print("  按 Ctrl+C 退出")
    print(f"{'=' * 50}\n")
    print("正在监听...\n")

    def audio_callback(indata, frames, time_info, status) -> None:  # noqa: ARG001
        nonlocal detection_count
        if status:
            print(f"[音频状态] {status}")
        pcm = (indata[:, 0] * 32767).astype(np.int16)
        if engine.process(pcm) == 0:
            detection_count += 1
            print(f"  >>> 检测到唤醒词「小具同学」! (第 {detection_count} 次) <<<")

    try:
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=CHUNK_SIZE,
            device=args.device,
            callback=audio_callback,
        ):
            while True:
                sd.sleep(100)
    except KeyboardInterrupt:
        print(f"\n\n检测结束。共检测到 {detection_count} 次唤醒词。")


if __name__ == "__main__":
    main()
