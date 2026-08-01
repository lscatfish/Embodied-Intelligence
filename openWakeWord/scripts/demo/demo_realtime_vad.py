"""
"小具同学"唤醒词实时检测 Demo - VAD 增强版本

集成 VAD (语音活动检测)，减少静音段误触发，提高检测准确性。

用法：
    uv run python demo_realtime_vad.py [--model-type mlp|cnn1d|sgd]

参数：
    --threshold  检测阈值（默认使用模型最优阈值）
    --vad-threshold  VAD 阈值（默认 0.5）
    --no-vad  禁用 VAD
    --device  音频输入设备索引
    --list-devices  列出所有音频设备
"""

import argparse
import pickle
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

from src.detector.wakeword_detector import WakeWordDetector
from src.models.neural_classifier import WakeWordClassifier

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
OUTPUT_DIR = PROJECT_ROOT / "output"

SAMPLE_RATE = 16000
CHUNK_SIZE = 1280  # 80ms，与 openWakeWord 一致


def load_classifier(model_type: str, device: str = "cpu"):
    """加载分类器"""
    if model_type in ["mlp", "cnn1d"]:
        model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
        if not model_path.exists():
            print(f"错误：神经网络模型文件不存在: {model_path}")
            print(f"请先运行: uv run python train_neural.py --model-type {model_type}")
            return None

        classifier = WakeWordClassifier.load(model_path, device=device)
        print(f"已加载神经网络模型: {model_path}")

        metadata_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}_metadata.json"
        optimal_threshold = 0.6
        if metadata_path.exists():
            import json
            with open(metadata_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
                optimal_threshold = metadata.get("optimal_threshold", 0.6)
            print(f"最优阈值: {optimal_threshold:.4f}")

        return classifier, optimal_threshold

    else:
        model_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"
        if not model_path.exists():
            print(f"错误：模型文件不存在: {model_path}")
            print("请先运行: uv run python train_model.py")
            return None

        with open(model_path, "rb") as f:
            data = pickle.load(f)
        classifier = data["model"]
        print(f"已加载 sklearn 模型: {model_path}")
        return classifier, 0.6


def main():
    parser = argparse.ArgumentParser(description="小具同学唤醒词实时检测 - VAD 增强版本")
    parser.add_argument(
        "--model-type",
        type=str,
        default="mlp",
        choices=["mlp", "cnn1d", "sgd"],
        help="模型类型",
    )
    parser.add_argument("--threshold", type=float, default=None, help="检测阈值")
    parser.add_argument("--vad-threshold", type=float, default=0.5, help="VAD 阈值")
    parser.add_argument("--no-vad", action="store_true", help="禁用 VAD")
    parser.add_argument("--device", type=int, default=None, help="音频输入设备索引")
    parser.add_argument("--list-devices", action="store_true", help="列出音频设备")
    parser.add_argument("--use-gpu", action="store_true", help="使用 GPU 加速")
    args = parser.parse_args()

    if args.list_devices:
        print(sd.query_devices())
        return

    device = "cuda" if args.use_gpu else "cpu"

    # 加载分类器
    result = load_classifier(args.model_type, device=device)
    if result is None:
        return
    classifier, optimal_threshold = result

    # 使用最优阈值或用户指定阈值
    threshold = args.threshold if args.threshold is not None else optimal_threshold

    # 创建检测器
    detector = WakeWordDetector(
        melspec_path=MODELS_DIR / "melspectrogram.onnx",
        embedding_path=MODELS_DIR / "embedding_model.onnx",
        classifier=classifier,
        n_feature_frames=16,
        vad_threshold=args.vad_threshold,
        detection_threshold=threshold,
        cooldown_seconds=2.0,
        use_vad=not args.no_vad,
        device=device,
    )

    print(f"\n{'=' * 60}")
    print(f"  小具同学 唤醒词检测 Demo - VAD 增强版本")
    print(f"  模型类型: {args.model_type.upper()}")
    print(f"  检测阈值: {threshold:.4f}")
    print(f"  VAD 阈值: {args.vad_threshold}")
    print(f"  VAD 状态: {'启用' if not args.no_vad else '禁用'}")
    print(f"  设备: {device}")
    print(f"  按 Ctrl+C 退出")
    print(f"{'=' * 60}\n")
    print("正在监听...\n")

    def audio_callback(indata, frames, time_info, status):
        if status:
            print(f"[音频状态] {status}")

        audio_int16 = (indata[:, 0] * 32767).astype(np.int16)
        result = detector.process_audio_chunk(audio_int16)

        if result is not None:
            if result["detected"]:
                print(f"  >>> 检测到唤醒词「小具同学」! (置信度: {result['probability']:.3f}, 第 {result['count']} 次) <<<")
            elif result["probability"] >= threshold * 0.7:
                # 接近阈值时显示指示
                prob = result["probability"]
                bar = "█" * int(prob * 20) + "░" * (20 - int(prob * 20))
                print(f"\r  [{bar}] {prob:.3f}", end="", flush=True)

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
        stats = detector.get_stats()
        print(f"\n\n检测结束。共检测到 {stats['detection_count']} 次唤醒词。")


if __name__ == "__main__":
    main()
