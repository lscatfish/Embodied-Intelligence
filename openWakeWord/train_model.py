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
QUIET_DIR = TRAIN_DATA_DIR / "quiet"
TRAIN_WAV_DIR = TRAIN_DATA_DIR / "wav"
NEGATIVE_WAV_DIR = TRAIN_DATA_DIR / "wav_negative"
QUIET_WAV_DIR = TRAIN_DATA_DIR / "wav_quiet"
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


def _resample_to(windows: np.ndarray, target: int, rng: np.random.Generator) -> np.ndarray:
    """把窗口数组重采样到 target 条：多则随机降采样（不放回），少则有放回过采样。"""
    n = len(windows)
    if target <= 0 or n == 0:
        return windows[:0]
    if n == target:
        return windows
    idx = rng.choice(n, target, replace=target > n)
    return windows[idx]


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
    """扫描正样本、负样本、静音目录，自动转换为 16kHz 16bit mono WAV。"""
    n_pos = convert_dir(TRAIN_DATA_DIR, TRAIN_WAV_DIR)
    n_neg = convert_dir(NEGATIVE_DIR, NEGATIVE_WAV_DIR)
    n_quiet = convert_dir(QUIET_DIR, QUIET_WAV_DIR)
    pos_total = len(list(TRAIN_WAV_DIR.glob("*.wav")))
    neg_total = len(list(NEGATIVE_WAV_DIR.glob("*.wav")))
    quiet_total = len(list(QUIET_WAV_DIR.glob("*.wav")))
    print(f"  正样本: +{n_pos} 新转换, 共 {pos_total} 个 WAV")
    print(f"  负样本: +{n_neg} 新转换, 共 {neg_total} 个 WAV")
    print(f"  静音样本: +{n_quiet} 新转换, 共 {quiet_total} 个 WAV")


def main(pos_ratio: float = 1.0, max_neg: int = 0, n_augments: int = 5, neg_mix: dict | None = None):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("=== 音频格式转换 ===")
    convert_audio_files()

    print("\n=== 加载 embedding 模型 ===")
    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    from scipy.signal import resample

    rng = np.random.default_rng(42)
    pos_features = []  # 正样本窗口
    empty_windows = np.empty((0, N_FEATURE_FRAMES * 96))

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
        pos_features.append(create_training_windows(embeddings))
        for aug_audio in augment_audio(audio, n_augments=n_augments, rng=rng):
            aug_emb = extractor.get_embeddings(aug_audio)
            if aug_emb.shape[0] > 0:
                pos_features.append(create_training_windows(aug_emb))

    # --- 负样本：三源分别并行提取，均不增强 ---
    def extract_windows(wav_path: Path, allow_resample: bool = False) -> np.ndarray | None:
        sr, audio = scipy.io.wavfile.read(str(wav_path))
        if sr != 16000:
            if not allow_resample:
                return None
            n_samples = int(len(audio) * 16000 / sr)
            audio = resample(audio.astype(np.float64), n_samples).astype(np.int16)
        embeddings = extractor.get_embeddings(audio)
        if embeddings.shape[0] == 0:
            return None
        return create_training_windows(embeddings)

    def extract_source(
        files: list[Path], desc: str, allow_resample: bool = False, target: int | None = None
    ) -> np.ndarray:
        """并行提取窗口。target>0 时随机打乱后分块提取，累计窗口达到 target 上限即提前停止，
        避免像 ESC-50 那样把全部文件都跑完再丢弃。"""
        files = list(files)
        if not files:
            return empty_windows
        if target is not None and target > 0 and len(files) > 1:
            files = [files[i] for i in rng.permutation(len(files))]
            want = int(target * 1.3) + 1  # 留冗余，供后续随机降采样到精确 target
        else:
            want = None
        feats: list[np.ndarray] = []
        total = 0
        chunk = 64
        pbar = tqdm(total=len(files), desc=desc)
        for i in range(0, len(files), chunk):
            batch = files[i : i + chunk]
            results = Parallel(n_jobs=-1, backend="threading")(
                delayed(extract_windows)(p, allow_resample) for p in batch
            )
            for w in results:
                if w is not None:
                    feats.append(w)
                    total += len(w)
            pbar.update(len(batch))
            if want is not None and total >= want:
                break
        pbar.close()
        return np.vstack(feats) if feats else empty_windows

    # ESC-50 文件极多，先按预算算出目标窗口数，提取时够了就停
    if max_neg > 0:
        if neg_mix is not None:
            total_w = sum(neg_mix.values()) or 1.0
            esc_target = int(round(max_neg * neg_mix["esc"] / total_w))
        else:
            esc_target = max_neg
    else:
        esc_target = None  # 未限总量则全量提取

    print("\n=== 负样本-自有 特征提取 ===")
    X_own = extract_source(sorted(NEGATIVE_WAV_DIR.glob("*.wav")), "自有负样本")

    X_esc = empty_windows
    if ESC50_DIR.exists():
        print("\n=== 负样本-ESC-50 特征提取（内存重采样，不复制）===")
        X_esc = extract_source(sorted(ESC50_DIR.glob("*.wav")), "ESC-50", allow_resample=True, target=esc_target)

    print("\n=== 负样本-静音 特征提取 ===")
    X_quiet = extract_source(sorted(QUIET_WAV_DIR.glob("*.wav")), "静音", allow_resample=True)

    X_pos = np.vstack(pos_features) if pos_features else empty_windows
    print(
        f"\n提取完成: 正样本 {len(X_pos)} | 负样本-自有 {len(X_own)} 负样本-ESC {len(X_esc)} 负样本-静音 {len(X_quiet)}"
    )

    # --- 负样本混合：按 --neg-mix 比例在三源间分配，再由 --max-neg 定总量 ---
    neg_sources = {"own": X_own, "esc": X_esc, "quiet": X_quiet}
    if neg_mix is not None:
        total_budget = max_neg if max_neg > 0 else sum(len(v) for v in neg_sources.values())
        total_w = sum(neg_mix.values()) or 1.0
        neg_parts = []
        name_map = {"own": "自有", "esc": "ESC", "quiet": "静音"}
        print(
            f"\n负样本混合 (总量 {total_budget}): "
            f"自有={neg_mix['own']} : ESC={neg_mix['esc']} : 静音={neg_mix['quiet']}"
        )
        for key, arr in neg_sources.items():
            target = int(round(total_budget * neg_mix[key] / total_w))
            part = _resample_to(arr, target, rng)
            neg_parts.append(part)
            print(f"  负样本-{name_map[key]}: {len(arr)} -> {len(part)} (权重 {neg_mix[key]})")
        X_neg = np.vstack(neg_parts) if neg_parts else empty_windows
    else:
        X_neg = np.vstack([X_own, X_esc, X_quiet])
        if max_neg > 0 and len(X_neg) > max_neg:
            idx = rng.choice(len(X_neg), max_neg, replace=False)
            X_neg = X_neg[idx]
            print(f"负样本随机采样: -> {len(X_neg)} (--max-neg {max_neg})")

    # --- 正样本过采样：按指定正负比例调整到目标数量 ---
    n_pos = len(X_pos)
    n_neg = len(X_neg)
    target_pos = int(round(pos_ratio * n_neg))
    if n_pos == 0:
        raise RuntimeError("未提取到任何正样本窗口，请检查 train_data/ 下的正样本音频")

    if target_pos > n_pos:
        repeat_factor = target_pos // n_pos
        remainder = target_pos % n_pos
        X_pos = np.vstack([np.tile(X_pos, (repeat_factor, 1)), X_pos[:remainder]])
        print(f"正样本过采样: {n_pos} -> {len(X_pos)} (目标比例 {pos_ratio}, x{repeat_factor}+{remainder})")
    elif 0 < target_pos < n_pos:
        idx = rng.choice(n_pos, target_pos, replace=False)
        X_pos = X_pos[idx]
        print(f"正样本降采样: {n_pos} -> {len(X_pos)} (目标比例 {pos_ratio})")

    X = np.vstack([X_neg, X_pos])
    y = np.concatenate([np.zeros(len(X_neg), dtype=int), np.ones(len(X_pos), dtype=int)])
    print(f"总样本: {len(y)}, 正样本: {int(y.sum())}, 负样本: {int((1 - y).sum())}")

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
    import argparse

    parser = argparse.ArgumentParser(description="训练小具同学唤醒词分类器")
    parser.add_argument(
        "--pos-ratio",
        type=float,
        default=1.0,
        help="正样本过采样后与负样本的目标数量比例。1.0=1:1 平衡，0.5=正样本为负样本一半（默认 1.0）",
    )
    parser.add_argument(
        "--max-neg",
        type=int,
        default=0,
        help="负样本窗口总数上限，随机采样。0=不限制，全量使用（默认 0）",
    )
    parser.add_argument(
        "--n-augments",
        type=int,
        default=5,
        help="每条正样本的数据增强倍数（默认 5）",
    )
    parser.add_argument(
        "--neg-mix",
        type=str,
        default=None,
        help="三源负样本权重，顺序固定为 [自有:ESC:静音]，如 1:2:3 表示 自有1/ESC2/静音3。配合 --max-neg 定总量；缺省则三源全量混合",
    )
    args = parser.parse_args()

    neg_mix = None
    if args.neg_mix:
        try:
            parts = [float(x) for x in args.neg_mix.split(":")]
        except ValueError:
            parser.error("--neg-mix 需为数字，如 1:4:2 (自有:ESC:静音)")
        if len(parts) != 3:
            parser.error("--neg-mix 需要三个用冒号分隔的数字，如 1:4:2 (自有:ESC:静音)")
        neg_mix = {"own": parts[0], "esc": parts[1], "quiet": parts[2]}

    main(pos_ratio=args.pos_ratio, max_neg=args.max_neg, n_augments=args.n_augments, neg_mix=neg_mix)
