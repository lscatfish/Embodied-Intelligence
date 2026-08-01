"""
"小具同学"唤醒词实时检测 Demo - 神经网络版本

通过麦克风采集音频，实时检测是否有人说了"小具同学"。
支持神经网络分类器和传统 sklearn 分类器。

用法：
    uv run python demo_realtime_neural.py [--model-type mlp|cnn1d|sgd]

参数：
    --threshold  检测阈值（默认 0.6）
    --device     音频输入设备索引（默认系统默认设备）
    --list-devices  列出所有音频设备
"""

import argparse
import pickle
import time
from collections import deque
from pathlib import Path

import numpy as np
import onnxruntime as ort
import sounddevice as sd

from src.models.neural_classifier import WakeWordClassifier

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
OUTPUT_DIR = PROJECT_ROOT / "output"

SAMPLE_RATE = 16000
CHUNK_SIZE = 1280  # 80ms，与 openWakeWord 一致
N_FEATURE_FRAMES = 16
DETECTION_COOLDOWN = 2.0  # 检测到唤醒词后的冷却时间（秒）


class EmbeddingExtractor:
    """使用 openWakeWord 的 ONNX 模型提取音频 embedding 特征。"""

    def __init__(self, melspec_path: str, embedding_path: str):
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.melspec_model = ort.InferenceSession(melspec_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.embedding_model = ort.InferenceSession(
            embedding_path, sess_options=opts, providers=["CPUExecutionProvider"]
        )
        # melspectrogram 缓冲区（与 openWakeWord 一致：76 帧 x 32 特征）
        self.melspec_buffer = np.ones((76, 32), dtype=np.float32)

    def process_audio_chunk(self, audio_int16: np.ndarray) -> np.ndarray | None:
        """处理一个音频块，返回新的 embedding（如果有）。"""
        audio_float = audio_int16.astype(np.float32)
        if len(audio_float.shape) < 2:
            audio_float = audio_float[None,]

        outputs = self.melspec_model.run(None, {"input": audio_float})
        spec = np.squeeze(outputs[0])
        spec = spec / 10 + 2

        # 追加到缓冲区
        self.melspec_buffer = np.vstack([self.melspec_buffer, spec])
        # 保留最近 76 帧
        if self.melspec_buffer.shape[0] > 76:
            self.melspec_buffer = self.melspec_buffer[-76:]

        if self.melspec_buffer.shape[0] == 76:
            batch = self.melspec_buffer[None, :, :, None].astype(np.float32)
            embedding = self.embedding_model.run(None, {"input_1": batch})[0]
            return embedding
        return None


def load_classifier(model_type: str, device: str = "cpu"):
    """加载分类器"""
    if model_type in ["mlp", "cnn1d"]:
        # 加载神经网络模型
        model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
        if not model_path.exists():
            print(f"错误：神经网络模型文件不存在: {model_path}")
            print(f"请先运行: uv run python train_neural.py --model-type {model_type}")
            return None

        classifier = WakeWordClassifier.load(model_path, device=device)
        print(f"已加载神经网络模型: {model_path}")

        # 加载元数据获取最优阈值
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
        # 加载传统 sklearn 模型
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
    parser = argparse.ArgumentParser(description="小具同学唤醒词实时检测 - 神经网络版本")
    parser.add_argument(
        "--model-type",
        type=str,
        default="mlp",
        choices=["mlp", "cnn1d", "sgd"],
        help="模型类型: mlp, cnn1d 或 sgd (传统 sklearn)",
    )
    parser.add_argument("--threshold", type=float, default=None, help="检测阈值（默认使用模型最优阈值）")
    parser.add_argument("--device", type=int, default=None, help="音频输入设备索引")
    parser.add_argument("--list-devices", action="store_true", help="列出音频设备")
    parser.add_argument("--use-gpu", action="store_true", help="使用 GPU 加速推理")
    args = parser.parse_args()

    if args.list_devices:
        print(sd.query_devices())
        return

    # 确定设备
    device = "cuda" if args.use_gpu else "cpu"

    # 加载分类器
    result = load_classifier(args.model_type, device=device)
    if result is None:
        return
    clf, optimal_threshold = result

    # 使用最优阈值或用户指定阈值
    threshold = args.threshold if args.threshold is not None else optimal_threshold

    # 加载 embedding 提取器
    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )
    print("已加载 embedding 模型")

    # embedding 历史缓冲区
    embedding_buffer: deque = deque(maxlen=N_FEATURE_FRAMES)
    last_detection_time = 0.0
    detection_count = 0

    print(f"\n{'=' * 50}")
    print(f"  小具同学 唤醒词检测 Demo - {args.model_type.upper()}")
    print(f"  阈值: {threshold:.4f}")
    print(f"  设备: {device}")
    print(f"  按 Ctrl+C 退出")
    print(f"{'=' * 50}\n")
    print("正在监听...\n")

    def audio_callback(indata, frames, time_info, status):
        nonlocal last_detection_time, detection_count

        if status:
            print(f"[音频状态] {status}")

        audio_int16 = (indata[:, 0] * 32767).astype(np.int16)
        embedding = extractor.process_audio_chunk(audio_int16)

        if embedding is not None:
            embedding_buffer.append(embedding.flatten())

            if len(embedding_buffer) == N_FEATURE_FRAMES:
                feature = np.array(list(embedding_buffer)).flatten().reshape(1, -1)

                # 预测概率
                if hasattr(clf, "predict_proba"):
                    prob = clf.predict_proba(feature)[0][1]
                else:
                    # 神经网络模型
                    prob = clf.predict_proba(feature)[0][1]

                now = time.time()
                if prob >= threshold and (now - last_detection_time) > DETECTION_COOLDOWN:
                    detection_count += 1
                    last_detection_time = now
                    print(f"  >>> 检测到唤醒词「小具同学」! (置信度: {prob:.3f}, 第 {detection_count} 次) <<<")
                elif prob >= threshold * 0.7:
                    # 接近阈值时显示指示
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
        print(f"\n\n检测结束。共检测到 {detection_count} 次唤醒词。")


if __name__ == "__main__":
    main()
