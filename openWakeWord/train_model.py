"""
训练"小具同学"唤醒词检测模型。

方案：使用 openWakeWord 的 melspectrogram + embedding 模型提取 96 维音频特征，
然后训练一个 LogisticRegression 分类器判断是否包含唤醒词。

用法：
    uv run python train_model.py
"""

import os
import pickle
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import scipy.io.wavfile
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report
from sklearn.model_selection import cross_val_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

MODELS_DIR = Path(__file__).parent / "models"
TRAIN_WAV_DIR = Path(__file__).parent / "train_data" / "wav"
OUTPUT_DIR = Path(__file__).parent / "output"

# 正样本：包含"小具同学"的录音
POSITIVE_PATTERNS = ["小具同学", "新录音"]
# 负样本：其他语音
NEGATIVE_PATTERNS = ["大学城西路", "重庆大学"]

# 每个 embedding 窗口对应的特征帧数（与 openWakeWord 一致）
N_FEATURE_FRAMES = 16  # 约 1.28 秒上下文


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

        # 计算 melspectrogram
        outputs = self.melspec_model.run(None, {"input": audio})
        spec = np.squeeze(outputs[0])
        spec = spec / 10 + 2  # 与 openWakeWord 一致的变换

        # 滑窗提取 embedding（窗口 76 帧，步长 8 帧）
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
        # 确保输出为 2D (N, 96)
        embeddings = embeddings.reshape(embeddings.shape[0], -1) if embeddings.ndim > 2 else embeddings
        return embeddings


def create_training_windows(embeddings: np.ndarray, n_frames: int = N_FEATURE_FRAMES) -> np.ndarray:
    """将 embedding 序列切分为固定长度的训练窗口。"""
    if embeddings.shape[0] < n_frames:
        # 填充短序列
        pad = np.zeros((n_frames - embeddings.shape[0], embeddings.shape[1]))
        embeddings = np.vstack([pad, embeddings])

    windows = []
    for i in range(0, embeddings.shape[0] - n_frames + 1, 2):  # 步长 2 增加样本
        windows.append(embeddings[i : i + n_frames].flatten())
    return np.array(windows)


def classify_file(filename: str) -> str | None:
    """根据文件名判断是正样本还是负样本。"""
    for p in POSITIVE_PATTERNS:
        if p in filename:
            return "positive"
    for p in NEGATIVE_PATTERNS:
        if p in filename:
            return "negative"
    return None


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("=== 加载 embedding 模型 ===")
    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    print("=== 提取训练特征 ===")
    all_features = []
    all_labels = []

    wav_files = sorted(TRAIN_WAV_DIR.glob("*.wav"))
    for wav_path in wav_files:
        label = classify_file(wav_path.name)
        if label is None:
            print(f"  [跳过] {wav_path.name}（未分类）")
            continue

        sr, audio = scipy.io.wavfile.read(str(wav_path))
        if sr != 16000:
            print(f"  [警告] {wav_path.name} 采样率 {sr} != 16000，跳过")
            continue

        embeddings = extractor.get_embeddings(audio)
        if embeddings.shape[0] == 0:
            print(f"  [警告] {wav_path.name} 无法提取 embedding")
            continue

        windows = create_training_windows(embeddings)
        label_val = 1 if label == "positive" else 0
        all_features.append(windows)
        all_labels.extend([label_val] * len(windows))
        print(f"  [{label:>8}] {wav_path.name}: {embeddings.shape[0]} embeddings -> {len(windows)} 窗口")

    X = np.vstack(all_features)
    y = np.array(all_labels)
    print(f"\n总样本: {len(y)}, 正样本: {y.sum()}, 负样本: {(1 - y).sum()}")

    print("\n=== 训练分类器 ===")
    clf = make_pipeline(StandardScaler(), LogisticRegression(random_state=42, max_iter=3000, C=0.01))

    # 交叉验证
    if len(y) > 10:
        scores = cross_val_score(clf, X, y, cv=min(5, len(y) // 2), scoring="accuracy")
        print(f"交叉验证准确率: {scores.mean():.3f} (+/- {scores.std():.3f})")

    # 全量训练
    clf.fit(X, y)
    y_pred = clf.predict(X)
    print(f"训练集准确率: {accuracy_score(y, y_pred):.3f}")
    print(classification_report(y, y_pred, target_names=["负样本", "正样本(小具同学)"]))

    # 保存模型
    model_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"
    with open(model_path, "wb") as f:
        pickle.dump({"model": clf, "n_feature_frames": N_FEATURE_FRAMES}, f)
    print(f"模型已保存: {model_path}")


if __name__ == "__main__":
    main()
