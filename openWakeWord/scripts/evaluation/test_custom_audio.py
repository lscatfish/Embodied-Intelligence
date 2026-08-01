"""
自定义音频检测脚本

随机测试音频文件（支持 MP3、WAV 等格式），验证模型质量。

用法：
    uv run python test_custom_audio.py --model-type cnn1d --files "audio1.mp3" "audio2.mp3" ...
    uv run python test_custom_audio.py --model-type cnn1d --dir "path/to/audio/dir"
"""

import argparse
import json
import pickle
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import onnxruntime as ort
import scipy.io.wavfile

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
OUTPUT_DIR = PROJECT_ROOT / "output"

N_FEATURE_FRAMES = 16
SAMPLE_RATE = 16000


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


def find_ffmpeg():
    """查找 ffmpeg"""
    import shutil
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    # 尝试 WinGet 路径
    winget_ffmpeg = list(Path.home().glob("AppData/Local/Microsoft/WinGet/Packages/*/ffmpeg-*/bin/ffmpeg.exe"))
    if winget_ffmpeg:
        return str(winget_ffmpeg[0])
    return None


def convert_to_wav(input_path: Path, output_path: Path) -> bool:
    """使用 ffmpeg 将音频转换为 16kHz 16bit mono WAV"""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        print("错误：未找到 ffmpeg，请先安装")
        return False

    try:
        result = subprocess.run(
            [ffmpeg, "-y", "-i", str(input_path), "-ar", "16000", "-ac", "1", "-sample_fmt", "s16", str(output_path)],
            capture_output=True,
            timeout=30,
        )
        return output_path.exists()
    except Exception as e:
        print(f"转换失败 {input_path.name}: {e}")
        return False


def load_classifier(model_type: str = "cnn1d"):
    """加载分类器"""
    if model_type in ["mlp", "cnn1d"]:
        from src.models.neural_classifier import WakeWordClassifier
        model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
        if not model_path.exists():
            print(f"错误：模型文件不存在: {model_path}")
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
            return None, 0.6

        with open(model_path, "rb") as f:
            data = pickle.load(f)
        classifier = data["model"]
        print(f"已加载 sklearn 模型: {model_path}")
        return classifier, 0.6


def predict_audio_file(extractor, classifier, audio_path: Path, threshold: float = 0.6):
    """预测单个音频文件"""
    # 如果是 MP3 或其他格式，先转换为 WAV
    if audio_path.suffix.lower() != ".wav":
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        if not convert_to_wav(audio_path, tmp_path):
            return None, None, f"转换失败: {audio_path.name}"
        audio_path = tmp_path

    try:
        sr, audio = scipy.io.wavfile.read(str(audio_path))
        if sr != SAMPLE_RATE:
            return None, None, f"采样率错误: {sr} (需要 {SAMPLE_RATE})"

        # 提取 embedding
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

        prediction = 1 if max_prob >= threshold else 0
        return max_prob, prediction, None

    except Exception as e:
        return None, None, f"处理错误: {e}"
    finally:
        # 清理临时文件
        if audio_path != audio_path and audio_path.exists():
            audio_path.unlink()


def main():
    parser = argparse.ArgumentParser(description="自定义音频检测")
    parser.add_argument("--model-type", type=str, default="cnn1d", choices=["sgd", "mlp", "cnn1d"], help="模型类型")
    parser.add_argument("--threshold", type=float, default=None, help="检测阈值（默认使用模型最优阈值）")
    parser.add_argument("--files", type=str, nargs="+", help="要测试的音频文件路径")
    parser.add_argument("--dir", type=str, help="要测试的音频目录")
    parser.add_argument("--labels", type=str, nargs="+", help="对应的标签（0=负样本，1=正样本），可选")
    args = parser.parse_args()

    # 加载分类器
    result = load_classifier(args.model_type)
    if result[0] is None:
        return
    clf, optimal_threshold = result

    # 使用最优阈值或用户指定阈值
    threshold = args.threshold if args.threshold is not None else optimal_threshold

    # 加载 embedding 提取器
    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    # 确定测试文件
    audio_files = []
    if args.files:
        audio_files = [Path(f) for f in args.files]
    elif args.dir:
        dir_path = Path(args.dir)
        for ext in ["*.mp3", "*.wav", "*.m4a", "*.flac"]:
            audio_files.extend(dir_path.glob(ext))
    else:
        print("错误：请指定 --files 或 --dir")
        return

    if not audio_files:
        print("错误：没有找到音频文件")
        return

    # 解析标签
    labels = None
    if args.labels:
        labels = [int(l) for l in args.labels]
        if len(labels) != len(audio_files):
            print(f"警告：标签数量 ({len(labels)}) 与文件数量 ({len(audio_files)}) 不匹配")
            labels = None

    print(f"\n{'=' * 70}")
    print(f"  自定义音频检测 - {args.model_type.upper()}")
    print(f"  阈值: {threshold:.4f}")
    print(f"  文件数: {len(audio_files)}")
    print(f"{'=' * 70}\n")

    results = []
    correct = 0
    total = 0

    for i, audio_path in enumerate(audio_files):
        if not audio_path.exists():
            print(f"[跳过] 文件不存在: {audio_path}")
            continue

        max_prob, prediction, error = predict_audio_file(extractor, clf, audio_path, threshold)

        if error:
            print(f"[错误] {audio_path.name}: {error}")
            continue

        # 确定真实标签
        true_label = labels[i] if labels else None
        label_str = f"真实:{'正' if true_label == 1 else '负'}" if true_label is not None else "未知"

        # 判断结果
        pred_str = "唤醒词" if prediction == 1 else "非唤醒词"

        # 如果有标签，计算准确率
        if true_label is not None:
            is_correct = prediction == true_label
            correct += is_correct
            total += 1
            status = "✓" if is_correct else "✗"
        else:
            status = "?"

        print(f"{status} {audio_path.name:<40} 置信度: {max_prob:.4f}  预测: {pred_str:<6}  {label_str}")

        results.append({
            "file": audio_path.name,
            "max_prob": float(max_prob),
            "prediction": prediction,
            "true_label": true_label,
        })

    # 统计
    print(f"\n{'=' * 70}")
    if total > 0:
        accuracy = correct / total
        print(f"准确率: {correct}/{total} = {accuracy:.2%}")

    # 按置信度排序显示
    print(f"\n按置信度排序:")
    sorted_results = sorted(results, key=lambda x: x["max_prob"], reverse=True)
    for r in sorted_results[:10]:
        label = "正" if r["true_label"] == 1 else ("负" if r["true_label"] == 0 else "?")
        print(f"  {r['file']:<40} {r['max_prob']:.4f}  ({label})")

    print(f"{'=' * 70}\n")


if __name__ == "__main__":
    main()
