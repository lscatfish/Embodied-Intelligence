"""
模型评估脚本

评估和比较不同唤醒词检测模型的性能。
支持 FAR/FRR 曲线、ROC 曲线、DET 曲线等评估指标。

用法：
    uv run python evaluate_model.py [--model-type mlp|cnn1d|sgd] [--test-dir path]
"""

import argparse
import json
import pickle
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import onnxruntime as ort
import scipy.io.wavfile
from sklearn.metrics import accuracy_score, classification_report, roc_curve, auc, det_curve

from src.models.neural_classifier import WakeWordClassifier

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
OUTPUT_DIR = PROJECT_ROOT / "output"
TRAIN_DATA_DIR = PROJECT_ROOT / "train_data"
TRAIN_WAV_DIR = TRAIN_DATA_DIR / "wav"
NEGATIVE_WAV_DIR = TRAIN_DATA_DIR / "wav_negative"
QUIET_WAV_DIR = TRAIN_DATA_DIR / "wav_quiet"

N_FEATURE_FRAMES = 16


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

    def get_embeddings(self, audio: np.ndarray) -> np.ndarray:
        """从 16kHz 16bit mono 音频提取 embedding 序列。返回 (N, 96)。"""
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
        embeddings = embeddings.reshape(embeddings.shape[0], -1) if embeddings.ndim > 2 else embeddings
        return embeddings


def load_classifier(model_type: str, device: str = "cpu"):
    """加载分类器"""
    if model_type in ["mlp", "cnn1d"]:
        model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
        if not model_path.exists():
            print(f"错误：神经网络模型文件不存在: {model_path}")
            return None

        classifier = WakeWordClassifier.load(model_path, device=device)
        print(f"已加载神经网络模型: {model_path}")

        metadata_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}_metadata.json"
        optimal_threshold = 0.6
        if metadata_path.exists():
            with open(metadata_path, "r", encoding="utf-8") as f:
                metadata = json.load(f)
                optimal_threshold = metadata.get("optimal_threshold", 0.6)

        return classifier, optimal_threshold

    else:
        model_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"
        if not model_path.exists():
            print(f"错误：模型文件不存在: {model_path}")
            return None

        with open(model_path, "rb") as f:
            data = pickle.load(f)
        classifier = data["model"]
        print(f"已加载 sklearn 模型: {model_path}")
        return classifier, 0.6


def evaluate_wav_file(extractor, classifier, wav_path: Path, threshold: float = 0.6):
    """评估单个 WAV 文件"""
    sr, audio = scipy.io.wavfile.read(str(wav_path))
    if sr != 16000:
        return None, None

    embeddings = extractor.get_embeddings(audio)
    if embeddings.shape[0] < N_FEATURE_FRAMES:
        pad = np.zeros((N_FEATURE_FRAMES - embeddings.shape[0], 96))
        embeddings = np.vstack([pad, embeddings])

    # 滑窗检测
    max_prob = 0.0
    all_probs = []
    for i in range(0, embeddings.shape[0] - N_FEATURE_FRAMES + 1, 2):
        window = embeddings[i : i + N_FEATURE_FRAMES].flatten().reshape(1, -1)
        prob = classifier.predict_proba(window)[0][1]
        all_probs.append(prob)
        max_prob = max(max_prob, prob)

    return max_prob, all_probs


def evaluate_directory(extractor, classifier, directory: Path, label: int, threshold: float = 0.6):
    """评估目录下的所有 WAV 文件"""
    wav_files = sorted(directory.glob("*.wav"))
    results = []

    print(f"\n评估 {directory.name} ({len(wav_files)} 个文件, 标签={label})...")
    for wav_path in wav_files:
        max_prob, all_probs = evaluate_wav_file(extractor, classifier, wav_path, threshold)
        if max_prob is not None:
            results.append({
                "file": wav_path.name,
                "label": label,
                "max_prob": max_prob,
                "prediction": 1 if max_prob >= threshold else 0,
                "all_probs": all_probs,
            })

    return results


def calculate_far_frr(results, thresholds):
    """计算不同阈值下的 FAR 和 FRR"""
    far_list = []  # False Accept Rate
    frr_list = []  # False Reject Rate

    for threshold in thresholds:
        fp = sum(1 for r in results if r["label"] == 0 and r["max_prob"] >= threshold)
        tn = sum(1 for r in results if r["label"] == 0 and r["max_prob"] < threshold)
        fn = sum(1 for r in results if r["label"] == 1 and r["max_prob"] < threshold)
        tp = sum(1 for r in results if r["label"] == 1 and r["max_prob"] >= threshold)

        far = fp / (fp + tn) if (fp + tn) > 0 else 0
        frr = fn / (fn + tp) if (fn + tp) > 0 else 0

        far_list.append(far)
        frr_list.append(frr)

    return far_list, frr_list


def plot_roc_curve(results, save_path: Path):
    """绘制 ROC 曲线"""
    y_true = [r["label"] for r in results]
    y_scores = [r["max_prob"] for r in results]

    fpr, tpr, thresholds = roc_curve(y_true, y_scores)
    roc_auc = auc(fpr, tpr)

    plt.figure(figsize=(10, 8))
    plt.plot(fpr, tpr, color="darkorange", lw=2, label=f"ROC curve (AUC = {roc_auc:.4f})")
    plt.plot([0, 1], [0, 1], color="navy", lw=2, linestyle="--", label="Random")
    plt.xlim([0.0, 1.0])
    plt.ylim([0.0, 1.05])
    plt.xlabel("False Positive Rate (FAR)")
    plt.ylabel("True Positive Rate (1 - FRR)")
    plt.title("Receiver Operating Characteristic (ROC) Curve")
    plt.legend(loc="lower right")
    plt.grid(True, alpha=0.3)
    plt.savefig(save_path, dpi=300, bbox_inches="tight")
    plt.close()

    print(f"ROC 曲线已保存: {save_path}")
    return roc_auc


def plot_det_curve(results, save_path: Path):
    """绘制 DET 曲线"""
    y_true = [r["label"] for r in results]
    y_scores = [r["max_prob"] for r in results]

    fpr, fnr, thresholds = det_curve(y_true, y_scores)

    plt.figure(figsize=(10, 8))
    plt.plot(fpr, fnr, color="darkorange", lw=2)
    plt.xscale("log")
    plt.yscale("log")
    plt.xlabel("False Alarm Rate (FAR)")
    plt.ylabel("Miss Rate (FRR)")
    plt.title("Detection Error Tradeoff (DET) Curve")
    plt.grid(True, alpha=0.3, which="both")
    plt.savefig(save_path, dpi=300, bbox_inches="tight")
    plt.close()

    print(f"DET 曲线已保存: {save_path}")


def plot_far_frr_curve(results, save_path: Path):
    """绘制 FAR-FRR 曲线"""
    thresholds = np.linspace(0, 1, 100)
    far_list, frr_list = calculate_far_frr(results, thresholds)

    # 找到 EER (Equal Error Rate)
    eer_idx = np.argmin(np.abs(np.array(far_list) - np.array(frr_list)))
    eer_threshold = thresholds[eer_idx]
    eer = (far_list[eer_idx] + frr_list[eer_idx]) / 2

    plt.figure(figsize=(10, 8))
    plt.plot(thresholds, far_list, label="FAR (False Accept Rate)", color="red", lw=2)
    plt.plot(thresholds, frr_list, label="FRR (False Reject Rate)", color="blue", lw=2)
    plt.axvline(x=eer_threshold, color="green", linestyle="--", label=f"EER = {eer:.4f} @ {eer_threshold:.4f}")
    plt.xlabel("Threshold")
    plt.ylabel("Error Rate")
    plt.title("FAR vs FRR Curve")
    plt.legend()
    plt.grid(True, alpha=0.3)
    plt.savefig(save_path, dpi=300, bbox_inches="tight")
    plt.close()

    print(f"FAR-FRR 曲线已保存: {save_path}")
    print(f"EER (Equal Error Rate): {eer:.4f} @ threshold = {eer_threshold:.4f}")

    return eer, eer_threshold


def main():
    parser = argparse.ArgumentParser(description="评估唤醒词检测模型")
    parser.add_argument(
        "--model-type",
        type=str,
        default="mlp",
        choices=["mlp", "cnn1d", "sgd"],
        help="模型类型",
    )
    parser.add_argument("--test-dir", type=str, default=None, help="自定义测试目录")
    parser.add_argument("--output-dir", type=str, default=str(PROJECT_ROOT / "evaluation_results"), help="评估结果输出目录")
    parser.add_argument("--use-gpu", action="store_true", help="使用 GPU 加速")
    args = parser.parse_args()

    device = "cuda" if args.use_gpu else "cpu"

    # 加载分类器
    result = load_classifier(args.model_type, device=device)
    if result is None:
        return
    classifier, optimal_threshold = result

    # 加载 embedding 提取器
    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    # 确定测试目录
    if args.test_dir:
        test_dirs = [(Path(args.test_dir), 1)]  # 假设自定义目录为正样本
    else:
        test_dirs = [
            (TRAIN_WAV_DIR, 1),  # 正样本
            (NEGATIVE_WAV_DIR, 0),  # 负样本
            (QUIET_WAV_DIR, 0),  # 静音样本
        ]

    # 评估所有测试文件
    all_results = []
    for test_dir, label in test_dirs:
        if test_dir.exists():
            results = evaluate_directory(extractor, classifier, test_dir, label, optimal_threshold)
            all_results.extend(results)

    if not all_results:
        print("错误：没有找到可评估的测试文件")
        return

    # 计算整体指标
    y_true = [r["label"] for r in all_results]
    y_pred = [r["prediction"] for r in all_results]
    y_scores = [r["max_prob"] for r in all_results]

    accuracy = accuracy_score(y_true, y_pred)
    print(f"\n{'=' * 60}")
    print(f"模型评估结果 - {args.model_type.upper()}")
    print(f"{'=' * 60}")
    print(f"总样本数: {len(all_results)}")
    print(f"正样本数: {sum(y_true)}")
    print(f"负样本数: {len(y_true) - sum(y_true)}")
    print(f"准确率: {accuracy:.4f}")
    print(f"最优阈值: {optimal_threshold:.4f}")

    print("\n分类报告:")
    print(classification_report(y_true, y_pred, target_names=["负样本", "正样本(小具同学)"]))

    # 创建输出目录
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # 绘制评估曲线
    print("\n生成评估图表...")
    roc_auc = plot_roc_curve(all_results, output_dir / f"roc_curve_{args.model_type}.png")
    plot_det_curve(all_results, output_dir / f"det_curve_{args.model_type}.png")
    eer, eer_threshold = plot_far_frr_curve(all_results, output_dir / f"far_frr_curve_{args.model_type}.png")

    # 保存评估结果
    evaluation_summary = {
        "model_type": args.model_type,
        "total_samples": len(all_results),
        "positive_samples": sum(y_true),
        "negative_samples": len(y_true) - sum(y_true),
        "accuracy": float(accuracy),
        "roc_auc": float(roc_auc),
        "eer": float(eer),
        "eer_threshold": float(eer_threshold),
        "optimal_threshold": float(optimal_threshold),
        "detailed_results": [
            {
                "file": r["file"],
                "label": r["label"],
                "max_prob": float(r["max_prob"]),
                "prediction": r["prediction"],
            }
            for r in all_results
        ],
    }

    summary_path = output_dir / f"evaluation_summary_{args.model_type}.json"
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(evaluation_summary, f, ensure_ascii=False, indent=2)

    print(f"\n评估结果已保存: {summary_path}")
    print(f"所有图表已保存到: {output_dir}")


if __name__ == "__main__":
    main()
