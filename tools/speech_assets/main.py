# SPDX-License-Identifier: Apache-2.0
"""生成预合成语音文件（assets/speech/）。

使用 Piper TTS 中文模型合成固定语句，避免实时 TTS 延迟。
模型从 speech_models/tts/zh/ 只读加载。

用法：
    uv run python tools/generate_speech_assets.py
"""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from embodied_agent.speech.engines.piper_tts import PiperTTS

REPO_ROOT = Path(__file__).resolve().parent.parent
MODEL_PATH = REPO_ROOT / "speech_models" / "tts" / "zh" / "zh_CN-huayan-medium.onnx"
OUTPUT_DIR = REPO_ROOT / "assets" / "speech"

# 预合成语句清单：文件名 → 文本
PHRASES: dict[str, str] = {
    "wakeup_reply.wav": "我已就绪，请下达指令",
    "not_clear.wav": "小具没有听清楚，请再讲一遍",
    "start_task1.wav": "开始执行场景识别任务",
    "start_task2.wav": "开始执行智能装配任务",
    "task_done.wav": "任务已完成",
    "all_done.wav": "两个任务均已完成",
    "stopped.wav": "已停止，机器人已复位",
    "card_failed.wav": "任务卡识别失败，请确认任务卡位置",
}


def write_wav(path: Path, pcm: np.ndarray, sample_rate: int) -> None:
    """把 int16 PCM 写成单声道 WAV 文件。"""
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def main() -> None:
    if not MODEL_PATH.exists():
        raise SystemExit(f"模型不存在: {MODEL_PATH}")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    tts = PiperTTS(MODEL_PATH)

    for filename, text in PHRASES.items():
        out_path = OUTPUT_DIR / filename
        pcm, sr = tts.synthesize(text)
        write_wav(out_path, pcm, sr)
        duration = len(pcm) / sr
        print(f"[OK] {filename}  ({duration:.1f}s)  <- {text}")

    print(f"\n完成：{len(PHRASES)} 个文件已生成到 {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
