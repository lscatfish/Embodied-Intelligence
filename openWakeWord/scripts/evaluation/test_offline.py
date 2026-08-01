"""
离线验证：用训练好的模型对 WAV 文件做检测，验证效果。

用法：
    uv run python test_offline.py [wav文件路径...]
    不传参数则测试 train_data/wav/ 下所有文件
"""

import argparse
import json
import pickle
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import scipy.io.wavfile

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
OUTPUT_DIR = PROJECT_ROOT / "output"
TRAIN_WAV_DIR = PROJECT_ROOT / "train_data" / "wav"

N_FEATURE_FRAMES = 16


class EmbeddingExtractor:
    def __init__(self, melspec_path: str, embedding_path: str):
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self.melspec_model = ort.InferenceSession(melspec_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.embedding_model = ort.InferenceSession(
            embedding_path, sess_options=opts, providers=["CPUExecutionProvider"]
        )

    def get_embeddings(self, audio: np.ndarray) -> np.ndarray:
        audio = audio.astype(np.float32)
        if len(audio.shape) < 2:
            audio = audio[None,]
        outputs = self.melspec_model.run(None, {"input": audio})
        spec = np.squeeze(outputs[0])
        spec = spec / 10 + 2

        window_size = 76
        step_size = 8
        windows = []
        for i in range(0, spec.shape[0], step_size):
            window = spec[i : i + window_size]
            if window.shape[0] == window_size:
                windows.append(window)

        if not windows:
            return np.empty((0, 96))

        batch = np.expand_dims(np.array(windows), axis=-1).astype(np.float32)
        embeddings = self.embedding_model.run(None, {"input_1": batch})[0]
        return embeddings


def load_classifier(model_type: str = "sgd"):
    """加载分类器"""
    if model_type in ["mlp", "cnn1d"]:
        # 加载神经网络模型
        from src.models.neural_classifier import WakeWordClassifier
        model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
        if not model_path.exists():
            print(f"错误：神经网络模型文件不存在: {model_path}")
            return None, 0.6

        classifier = WakeWordClassifier.load(model_path, device="cpu")
        print(f"已加载神经网络模型: {model_path}")

        # 加载元数据获取最优阈值
        metadata_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}_metadata.json"
        optimal_threshold = 0.6
        if metadata_path.exists():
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
            return None, 0.6

        with open(model_path, "rb") as f:
            data = pickle.load(f)
        classifier = data["model"]
        print(f"已加载 sklearn 模型: {model_path}")
        return classifier, 0.6


def main():
    parser = argparse.ArgumentParser(description="离线验证唤醒词检测模型")
    parser.add_argument("wav_files", nargs="*", help="要测试的 WAV 文件路径")
    parser.add_argument("--model-type", type=str, default="sgd", choices=["sgd", "mlp", "cnn1d"], help="模型类型")
    parser.add_argument("--threshold", type=float, default=None, help="检测阈值（默认使用模型最优阈值）")
    args = parser.parse_args()

    # 加载分类器
    result = load_classifier(args.model_type)
    if result[0] is None:
        return
    clf, optimal_threshold = result

    # 使用最优阈值或用户指定阈值
    threshold = args.threshold if args.threshold is not None else optimal_threshold

    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    # 确定测试文件
    if args.wav_files:
        wav_files = [Path(p) for p in args.wav_files]
    else:
        wav_files = sorted(TRAIN_WAV_DIR.glob("*.wav"))

    print(f"\n使用模型: {args.model_type.upper()}, 阈值: {threshold:.4f}")
    print(f"{'文件':<45} {'最大置信度':>8}  {'判定':>6}")
    print("-" * 70)

    for wav_path in wav_files:
        if not wav_path.exists():
            print(f"  [跳过] {wav_path}: 文件不存在")
            continue

        sr, audio = scipy.io.wavfile.read(str(wav_path))
        if sr != 16000:
            print(f"  [跳过] {wav_path.name}: 采样率 {sr}")
            continue

        embeddings = extractor.get_embeddings(audio)
        if embeddings.shape[0] < N_FEATURE_FRAMES:
            pad = np.zeros((N_FEATURE_FRAMES - embeddings.shape[0], 96))
            embeddings = np.vstack([pad, embeddings])

        # 滑窗检测
        max_prob = 0.0
        for i in range(0, embeddings.shape[0] - N_FEATURE_FRAMES + 1, 2):
            window = embeddings[i : i + N_FEATURE_FRAMES].flatten().reshape(1, -1)
            prob = clf.predict_proba(window)[0][1]
            max_prob = max(max_prob, prob)

        verdict = "唤醒词" if max_prob >= threshold else "非唤醒词"
        print(f"  {wav_path.name:<43} {max_prob:>8.3f}  {verdict:>6}")


if __name__ == "__main__":
    main()
