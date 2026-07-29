"""
训练"小具同学"唤醒词检测模型。

方案：使用 openWakeWord 的 melspectrogram + embedding 模型提取 96 维音频特征，
然后训练一个 LogisticRegression 分类器判断是否包含唤醒词。

自动检测 train_data/ 下所有音频文件（m4a/mp3/flac/ogg/aac/wma），
转换为 16kHz 16bit mono WAV 后进行训练。

用法：
    uv run python train_model.py
"""

import pickle
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import scipy.io.wavfile
from joblib import Parallel, delayed
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report
from sklearn.model_selection import cross_val_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from tqdm import tqdm

MODELS_DIR = Path(__file__).parent / "models"
TRAIN_DATA_DIR = Path(__file__).parent / "train_data"
NEGATIVE_DIR = TRAIN_DATA_DIR / "negative"
TRAIN_WAV_DIR = TRAIN_DATA_DIR / "wav"
NEGATIVE_WAV_DIR = TRAIN_DATA_DIR / "wav_negative"
OUTPUT_DIR = Path(__file__).parent / "output"

AUDIO_EXTENSIONS = {".m4a", ".mp3", ".flac", ".ogg", ".aac", ".wma"}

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


def augment_audio(audio: np.ndarray, n_augments: int = 5, rng: np.random.Generator | None = None) -> list[np.ndarray]:
    """对原始 16kHz int16 音频做数据增强，返回增强后的音频列表。"""
    if rng is None:
        rng = np.random.default_rng(42)
    augmented = []
    for _ in range(n_augments):
        x = audio.copy().astype(np.float32)

        # 时间偏移（最多 ±1600 样本 = ±100ms）
        shift = rng.integers(-1600, 1600)
        if shift > 0:
            x = np.concatenate([np.zeros(shift), x[:-shift]])
        elif shift < 0:
            x = np.concatenate([x[-shift:], np.zeros(-shift)])

        # 变速（0.9x ~ 1.1x）
        speed = rng.uniform(0.9, 1.1)
        if abs(speed - 1.0) > 0.01:
            indices = np.arange(0, len(x), speed)
            indices = indices[indices < len(x)].astype(int)
            x = x[indices]

        # 加高斯噪声（SNR 20~40 dB）
        snr_db = rng.uniform(20, 40)
        signal_power = np.mean(x**2) + 1e-8
        noise_power = signal_power / (10 ** (snr_db / 10))
        noise = rng.normal(0, np.sqrt(noise_power), len(x))
        x = x + noise

        # 音量扰动（0.7x ~ 1.3x）
        gain = rng.uniform(0.7, 1.3)
        x = x * gain

        # 截断回 int16 范围
        x = np.clip(x, -32768, 32767).astype(np.int16)
        augmented.append(x)
    return augmented


def convert_dir(src_dir: Path, dst_dir: Path, recursive: bool = False, max_files: int = 0) -> int:
    """将 src_dir 下的音频文件统一转换为 16kHz 16bit mono WAV 到 dst_dir。max_files>0 时随机采样。"""
    dst_dir.mkdir(parents=True, exist_ok=True)
    all_extensions = AUDIO_EXTENSIONS | {".wav"}
    if recursive:
        audio_files = [f for f in src_dir.rglob("*") if f.is_file() and f.suffix.lower() in all_extensions]
    else:
        audio_files = [f for f in src_dir.iterdir() if f.is_file() and f.suffix.lower() in all_extensions]

    if max_files > 0 and len(audio_files) > max_files:
        rng = np.random.default_rng(42)
        indices = rng.choice(len(audio_files), max_files, replace=False)
        audio_files = [audio_files[i] for i in sorted(indices)]

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg and audio_files:
        print("  [错误] 未找到 ffmpeg，请安装后重试")
        sys.exit(1)

    converted = 0
    for src in sorted(audio_files):
        dst = dst_dir / f"{src.stem}.wav"
        if dst.exists():
            continue
        subprocess.run(
            [ffmpeg, "-y", "-i", str(src), "-ar", "16000", "-ac", "1", "-sample_fmt", "s16", str(dst)],
            capture_output=True,
        )
        if dst.exists():
            converted += 1
        else:
            print(f"  [警告] 转换失败: {src.name}")

    return converted


ESC50_DIR = TRAIN_DATA_DIR / "ESC-50-master" / "audio"


def convert_audio_files():
    """扫描正样本和负样本目录，自动转换为 16kHz 16bit mono WAV。"""
    n_pos = convert_dir(TRAIN_DATA_DIR, TRAIN_WAV_DIR)
    n_neg = convert_dir(NEGATIVE_DIR, NEGATIVE_WAV_DIR)
    pos_total = len(list(TRAIN_WAV_DIR.glob("*.wav")))
    neg_total = len(list(NEGATIVE_WAV_DIR.glob("*.wav")))
    print(f"  正样本: +{n_pos} 新转换, 共 {pos_total} 个 WAV")
    print(f"  负样本: +{n_neg} 新转换, 共 {neg_total} 个 WAV")


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("=== 音频格式转换 ===")
    convert_audio_files()

    print("\n=== 加载 embedding 模型 ===")
    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    rng = np.random.default_rng(42)
    all_features = []
    all_labels = []

    # --- 正样本：串行提取 + 数据增强 ---
    print("\n=== 正样本特征提取（含增强）===")
    pos_files = sorted(TRAIN_WAV_DIR.glob("*.wav"))
    for wav_path in tqdm(pos_files, desc="正样本"):
        sr, audio = scipy.io.wavfile.read(str(wav_path))
        if sr != 16000:
            continue
        embeddings = extractor.get_embeddings(audio)
        if embeddings.shape[0] == 0:
            continue
        windows = create_training_windows(embeddings)
        all_features.append(windows)
        all_labels.extend([1] * len(windows))
        for aug_audio in augment_audio(audio, n_augments=5, rng=rng):
            aug_emb = extractor.get_embeddings(aug_audio)
            if aug_emb.shape[0] > 0:
                aug_windows = create_training_windows(aug_emb)
                all_features.append(aug_windows)
                all_labels.extend([1] * len(aug_windows))

    # --- 负样本：并行提取，不增强 ---
    print("\n=== 负样本特征提取 ===")
    neg_files = sorted(NEGATIVE_WAV_DIR.glob("*.wav"))

    def extract_neg(wav_path: Path) -> np.ndarray | None:
        sr, audio = scipy.io.wavfile.read(str(wav_path))
        if sr != 16000:
            return None
        embeddings = extractor.get_embeddings(audio)
        if embeddings.shape[0] == 0:
            return None
        return create_training_windows(embeddings)

    neg_results = Parallel(n_jobs=-1, backend="threading")(
        delayed(extract_neg)(p) for p in tqdm(neg_files, desc="负样本")
    )
    for windows in neg_results:
        if windows is not None:
            all_features.append(windows)
            all_labels.extend([0] * len(windows))

    # --- ESC-50：并行提取，内存重采样，不复制 ---
    if ESC50_DIR.exists():
        from scipy.signal import resample

        print("\n=== ESC-50 环境声音特征提取 ===")
        esc_files = sorted(ESC50_DIR.glob("*.wav"))

        def extract_esc(wav_path: Path) -> np.ndarray | None:
            sr, audio = scipy.io.wavfile.read(str(wav_path))
            if sr != 16000:
                n_samples = int(len(audio) * 16000 / sr)
                audio = resample(audio.astype(np.float64), n_samples).astype(np.int16)
            embeddings = extractor.get_embeddings(audio)
            if embeddings.shape[0] == 0:
                return None
            return create_training_windows(embeddings)

        esc_results = Parallel(n_jobs=-1, backend="threading")(
            delayed(extract_esc)(p) for p in tqdm(esc_files, desc="ESC-50")
        )
        for windows in esc_results:
            if windows is not None:
                all_features.append(windows)
                all_labels.extend([0] * len(windows))

    X = np.vstack(all_features)
    y = np.array(all_labels)

    # 正样本过采样平衡
    pos_mask = y == 1
    neg_mask = y == 0
    n_pos = pos_mask.sum()
    n_neg = neg_mask.sum()
    if n_pos < n_neg:
        repeat_factor = n_neg // n_pos
        remainder = n_neg % n_pos
        X_pos = X[pos_mask]
        y_pos = y[pos_mask]
        X_pos_up = np.vstack([np.tile(X_pos, (repeat_factor, 1)), X_pos[:remainder]])
        y_pos_up = np.concatenate([np.tile(y_pos, repeat_factor), y_pos[:remainder]])
        X = np.vstack([X[neg_mask], X_pos_up])
        y = np.concatenate([y[neg_mask], y_pos_up])
        print(f"\n正样本过采样: {n_pos} -> {len(y_pos_up)} (x{repeat_factor}+{remainder})")

    print(f"总样本: {len(y)}, 正样本: {y.sum()}, 负样本: {(1 - y).sum()}")

    print("\n=== 训练分类器 ===")
    clf = make_pipeline(StandardScaler(), LogisticRegression(random_state=42, max_iter=3000, C=0.01))

    if len(y) > 10:
        scores = cross_val_score(clf, X, y, cv=min(5, len(y) // 2), scoring="accuracy")
        print(f"交叉验证准确率: {scores.mean():.3f} (+/- {scores.std():.3f})")

    clf.fit(X, y)
    y_pred = clf.predict(X)
    print(f"训练集准确率: {accuracy_score(y, y_pred):.3f}")
    print(classification_report(y, y_pred, target_names=["负样本", "正样本(小具同学)"]))

    model_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"
    with open(model_path, "wb") as f:
        pickle.dump({"model": clf, "n_feature_frames": N_FEATURE_FRAMES}, f)
    print(f"模型已保存: {model_path}")


if __name__ == "__main__":
    main()
