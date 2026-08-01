"""
增强版训练脚本

集成混响模拟、远场模拟和噪声混合等高级数据增强技术。
针对比赛环境（嘈杂、远场）优化模型性能。

用法：
    uv run python train_enhanced.py [--model-type mlp|cnn1d] [--use-reverb] [--use-far-field]
"""

import argparse
import json
import pickle
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import scipy.io.wavfile
from joblib import Parallel, delayed
from scipy.signal import resample
from sklearn.metrics import accuracy_score, classification_report, roc_curve, auc
from sklearn.preprocessing import StandardScaler
from tqdm import tqdm

from src.models.neural_classifier import create_classifier
from src.augmentation import ReverbSimulator, FarFieldSimulator, NoiseMixer

PROJECT_ROOT = Path(__file__).parent.parent.parent
MODELS_DIR = PROJECT_ROOT / "src" / "models"
TRAIN_DATA_DIR = PROJECT_ROOT / "train_data"
NEGATIVE_DIR = TRAIN_DATA_DIR / "negative"
QUIET_DIR = TRAIN_DATA_DIR / "quiet"
TRAIN_WAV_DIR = TRAIN_DATA_DIR / "wav"
NEGATIVE_WAV_DIR = TRAIN_DATA_DIR / "wav_negative"
QUIET_WAV_DIR = TRAIN_DATA_DIR / "wav_quiet"
ESC50_DIR = TRAIN_DATA_DIR / "ESC-50-master" / "audio"
MANDARIN_DIR = TRAIN_DATA_DIR / "Mandarin_Chinese_Conversational_Speech_Corpus" / "WAV"
OUTPUT_DIR = PROJECT_ROOT / "output"
CACHE_DIR = OUTPUT_DIR / "feature_cache"

AUDIO_EXTENSIONS = {".m4a", ".mp3", ".flac", ".ogg", ".aac", ".wma"}

# 每个 embedding 窗口对应的特征帧数（与 openWakeWord 一致）
N_FEATURE_FRAMES = 16  # 约 1.28 秒上下文
FEATURE_DIM = N_FEATURE_FRAMES * 96

# 长音频分段提取：30 秒一段，段间保留 2 秒重叠覆盖窗口上下文
SEGMENT_SAMPLES = 30 * 16000
OVERLAP_SAMPLES = 2 * 16000

# 负样本源定义：key -> (中文名, 目录, 是否允许内存重采样)
NEG_SOURCES = {
    "own": ("自有", NEGATIVE_WAV_DIR, False),
    "esc": ("ESC", ESC50_DIR, True),
    "mandarin": ("普通话", MANDARIN_DIR, False),
    "quiet": ("静音", QUIET_WAV_DIR, True),
}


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


def augment_audio_basic(audio: np.ndarray, n_augments: int = 5, rng: np.random.Generator | None = None) -> list[np.ndarray]:
    """基础数据增强：时间偏移、变速、加噪、音量扰动"""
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


def augment_audio_advanced(
    audio: np.ndarray,
    reverb_sim: ReverbSimulator,
    far_field_sim: FarFieldSimulator,
    noise_mixer: NoiseMixer,
    n_augments: int = 3,
    use_reverb: bool = True,
    use_far_field: bool = True,
    use_noise_mix: bool = True,
    rng: np.random.Generator | None = None,
) -> list[np.ndarray]:
    """高级数据增强：混响、远场、噪声混合"""
    if rng is None:
        rng = np.random.default_rng(42)

    augmented = []

    for _ in range(n_augments):
        x = audio.copy()

        # 应用混响
        if use_reverb and rng.random() > 0.5:
            x = reverb_sim.apply_random_reverb(x)

        # 应用远场效果
        if use_far_field and rng.random() > 0.5:
            x = far_field_sim.apply_far_field_effect(x)

        # 混合噪声
        if use_noise_mix and rng.random() > 0.5:
            x = noise_mixer.mix_random_noise(x)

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

    # 自动检测 ffmpeg（包括 WinGet 安装的路径）
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        # 尝试从 WinGet 安装路径查找
        winget_ffmpeg = list(Path.home().glob("AppData/Local/Microsoft/WinGet/Packages/*/ffmpeg-*/bin/ffmpeg.exe"))
        if winget_ffmpeg:
            ffmpeg = str(winget_ffmpeg[0])
            print(f"  [信息] 使用 WinGet 安装的 ffmpeg: {ffmpeg}")

    if not ffmpeg and audio_files:
        print("  [错误] 未找到 ffmpeg，请安装后重试")
        print("  安装命令: winget install ffmpeg")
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


# ---------------------------------------------------------------------------
# 阶段 1：流式特征提取 → 磁盘缓存
# ---------------------------------------------------------------------------


def extract_file_windows(
    extractor: EmbeddingExtractor, wav_path: Path, allow_resample: bool = False
) -> np.ndarray | None:
    """提取单个文件的全部训练窗口。长音频按 30 秒分段处理，控制单次内存占用。"""
    sr, audio = scipy.io.wavfile.read(str(wav_path))
    if sr != 16000:
        if not allow_resample:
            return None
        n_samples = int(len(audio) * 16000 / sr)
        audio = resample(audio.astype(np.float64), n_samples).astype(np.int16)

    parts = []
    for start in range(0, len(audio), SEGMENT_SAMPLES):
        seg = audio[max(0, start - OVERLAP_SAMPLES) : start + SEGMENT_SAMPLES]
        embeddings = extractor.get_embeddings(seg)
        if embeddings.shape[0] == 0:
            continue
        parts.append(create_training_windows(embeddings).astype(np.float32))
    if not parts:
        return None
    return np.vstack(parts)


class FeatureCache:
    """磁盘特征缓存：每源一个子目录，窗口按分块 .npy 顺序存储。"""

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self.meta_path = cache_dir / "meta.json"

    def source_dir(self, source: str) -> Path:
        return self.cache_dir / source

    def reset_source(self, source: str):
        d = self.source_dir(source)
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    def chunk_files(self, source: str) -> list[Path]:
        return sorted(self.source_dir(source).glob("*.npy"))

    def append(self, source: str, seq: int, windows: np.ndarray):
        np.save(self.source_dir(source) / f"{seq:06d}.npy", windows.astype(np.float32))

    def counts(self) -> dict[str, int]:
        if not self.meta_path.exists():
            return {}
        return json.loads(self.meta_path.read_text(encoding="utf-8")).get("counts", {})

    def save_counts(self, counts: dict[str, int]):
        self.meta_path.write_text(
            json.dumps({"counts": counts, "feature_dim": FEATURE_DIM}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def extract_source_to_cache(
    cache: FeatureCache,
    extractor: EmbeddingExtractor,
    source: str,
    files: list[Path],
    desc: str,
    allow_resample: bool = False,
    target: int | None = None,
    chunk: int = 16,
    rng: np.random.Generator | None = None,
) -> int:
    """并行提取一个源的全部窗口并流式写入缓存，返回窗口总数。"""
    cache.reset_source(source)
    files = list(files)
    if not files:
        return 0
    want = None
    if target is not None and target > 0 and len(files) > 1:
        if rng is not None:
            files = [files[i] for i in rng.permutation(len(files))]
        want = int(target * 1.3) + 1  # 留冗余，供后续随机选取到精确 target

    total = 0
    seq = 0
    pbar = tqdm(total=len(files), desc=desc)
    for i in range(0, len(files), chunk):
        batch = files[i : i + chunk]
        results = Parallel(n_jobs=-1, backend="threading")(
            delayed(extract_file_windows)(extractor, p, allow_resample) for p in batch
        )
        for w in results:
            if w is not None and len(w):
                cache.append(source, seq, w)
                seq += 1
                total += len(w)
        pbar.update(len(batch))
        if want is not None and total >= want:
            break
    pbar.close()
    return total


def extract_positives_to_cache_enhanced(
    cache: FeatureCache,
    extractor: EmbeddingExtractor,
    n_augments: int,
    rng: np.random.Generator,
    use_reverb: bool = True,
    use_far_field: bool = True,
    use_noise_mix: bool = True,
) -> int:
    """正样本：串行提取 + 增强数据增强，流式写入缓存。返回窗口总数。"""
    cache.reset_source("pos")
    total = 0
    seq = 0
    pos_files = sorted(TRAIN_WAV_DIR.glob("*.wav"))

    # 初始化增强器
    reverb_sim = ReverbSimulator()
    far_field_sim = FarFieldSimulator()
    noise_mixer = NoiseMixer([ESC50_DIR, QUIET_WAV_DIR])

    for wav_path in tqdm(pos_files, desc="正样本"):
        sr, audio = scipy.io.wavfile.read(str(wav_path))
        if sr != 16000:
            continue

        # 基础增强
        basic_variants = [audio] + augment_audio_basic(audio, n_augments=n_augments, rng=rng)

        # 高级增强
        advanced_variants = augment_audio_advanced(
            audio,
            reverb_sim,
            far_field_sim,
            noise_mixer,
            n_augments=n_augments // 2,
            use_reverb=use_reverb,
            use_far_field=use_far_field,
            use_noise_mix=use_noise_mix,
            rng=rng,
        )

        # 合并所有变体
        all_variants = basic_variants + advanced_variants

        parts = []
        for x in all_variants:
            embeddings = extractor.get_embeddings(x)
            if embeddings.shape[0] > 0:
                parts.append(create_training_windows(embeddings).astype(np.float32))
        if parts:
            w = np.vstack(parts)
            cache.append("pos", seq, w)
            seq += 1
            total += len(w)

    return total


# ---------------------------------------------------------------------------
# 阶段 2：按预算选取窗口 → 单一 memmap + 增量拟合 StandardScaler
# ---------------------------------------------------------------------------


def _select_indices(n: int, target: int, rng: np.random.Generator) -> np.ndarray:
    """从 n 条窗口中选 target 条的下标：多则不放回降采样，少则有放回过采样。"""
    if target <= 0 or n == 0:
        return np.empty(0, dtype=np.int64)
    if n == target:
        return np.arange(n, dtype=np.int64)
    return np.sort(rng.choice(n, target, replace=target > n).astype(np.int64))


def consolidate_to_memmap(
    cache: FeatureCache,
    counts: dict[str, int],
    max_neg: int,
    neg_mix: dict | None,
    rng: np.random.Generator,
    pos_ratio: float = 1.0,
) -> tuple[np.memmap, np.ndarray, StandardScaler]:
    """按 --neg-mix / --max-neg 选取负样本窗口，与全部正样本一起逐块拷贝进 memmap。"""
    neg_counts = {k: counts.get(k, 0) for k in NEG_SOURCES}
    n_pos = counts.get("pos", 0)
    if n_pos == 0:
        raise RuntimeError("未提取到任何正样本窗口，请检查 train_data/ 下的正样本音频")

    # pos_ratio 物理约束：负样本上限 = n_pos / pos_ratio（pos_ratio=1.0 → 1:1）
    auto_cap = int(n_pos / pos_ratio) if pos_ratio > 0 else 0
    if max_neg > 0:
        effective_max = min(max_neg, auto_cap)
        if effective_max < max_neg:
            print(f"\n--max-neg {max_neg} 超出 pos-ratio 平衡上限 {auto_cap}，自动截断")
    else:
        effective_max = auto_cap

    # 计算每源选取量
    if neg_mix is not None:
        total_budget = effective_max if effective_max > 0 else sum(neg_counts.values())
        total_w = sum(neg_mix.values()) or 1.0
        targets = {k: int(round(total_budget * neg_mix[k] / total_w)) for k in NEG_SOURCES}
        print(
            f"\n负样本混合 (总量 {total_budget}, 正样本 {n_pos}, 比例 1:{total_budget / max(n_pos, 1):.1f}): "
            + " : ".join(f"{NEG_SOURCES[k][0]}={neg_mix[k]}" for k in NEG_SOURCES)
        )
    elif effective_max > 0 and sum(neg_counts.values()) > effective_max:
        # 无 mix 时按各源占比等比例缩减到 effective_max
        total_n = sum(neg_counts.values())
        targets = {k: int(round(effective_max * v / total_n)) for k, v in neg_counts.items()}
        print(f"\n负样本按占比缩减到 {effective_max}（pos-ratio={pos_ratio} 平衡约束）")
    else:
        targets = dict(neg_counts)

    selections: dict[str, np.ndarray] = {}
    for key, n in neg_counts.items():
        sel = _select_indices(n, targets[key], rng)
        selections[key] = sel
        print(f"  负样本-{NEG_SOURCES[key][0]}: {n} -> {len(sel)}")
    n_neg = sum(len(s) for s in selections.values())

    n_total = n_neg + n_pos
    features_path = OUTPUT_DIR / "features.dat"
    features = np.memmap(features_path, dtype=np.float32, mode="w+", shape=(n_total, FEATURE_DIM))
    labels = np.empty(n_total, dtype=np.int8)
    scaler = StandardScaler()

    cursor = 0

    def copy_source(source: str, sel: np.ndarray | None, label: int):
        """按（已排序的）选取下标逐块拷贝该源窗口到 memmap，None 表示全取。"""
        nonlocal cursor
        offset = 0
        for chunk_path in cache.chunk_files(source):
            arr = np.load(chunk_path)
            if sel is None:
                rows = arr
            else:
                local = sel[(sel >= offset) & (sel < offset + len(arr))] - offset
                rows = arr[local]
            if len(rows):
                features[cursor : cursor + len(rows)] = rows
                labels[cursor : cursor + len(rows)] = label
                scaler.partial_fit(rows)
                cursor += len(rows)
            offset += len(arr)

    print("\n=== 整合特征到 memmap（增量拟合 StandardScaler）===")
    for key in NEG_SOURCES:
        copy_source(key, selections[key], label=0)
    copy_source("pos", None, label=1)
    assert cursor == n_total, f"拷贝数量不一致: {cursor} != {n_total}"
    features.flush()
    return features, labels, scaler


# ---------------------------------------------------------------------------
# 阶段 3：训练神经网络分类器
# ---------------------------------------------------------------------------


def train_neural_classifier(
    features: np.memmap,
    labels: np.ndarray,
    scaler: StandardScaler,
    model_type: str = "mlp",
    pos_ratio: float = 1.0,
    epochs: int = 20,
    batch_size: int = 256,
    learning_rate: float = 1e-3,
    device: str = "cpu",
    rng: np.random.Generator | None = None,
):
    """训练神经网络分类器"""
    if rng is None:
        rng = np.random.default_rng(42)

    n_total = len(labels)
    n_pos = int(labels.sum())
    n_neg = n_total - n_pos

    # 计算样本权重
    w_pos = pos_ratio * n_neg / max(n_pos, 1)
    sample_weight = np.where(labels == 1, w_pos, 1.0)

    print(f"总样本: {n_total}, 正样本: {n_pos}, 负样本: {n_neg}, 正样本权重: {w_pos:.2f}")

    # 创建分类器
    classifier = create_classifier(
        model_type=model_type,
        input_dim=FEATURE_DIM,
        n_frames=N_FEATURE_FRAMES,
        n_features=96,
        device=device,
    )

    # 加载数据到内存（如果数据量不大）或分批训练
    print("\n=== 加载训练数据 ===")
    X = np.array(features)
    y = labels.astype(int)

    # 训练模型
    print(f"\n=== 训练 {model_type.upper()} 分类器 ===")
    classifier.fit(
        X,
        y,
        sample_weight=sample_weight,
        epochs=epochs,
        batch_size=batch_size,
        learning_rate=learning_rate,
        validation_split=0.1,
        early_stopping_patience=5,
        verbose=True,
    )

    # 评估
    print("\n=== 模型评估 ===")
    y_pred = classifier.predict(X)
    y_proba = classifier.predict_proba(X)[:, 1]

    accuracy = accuracy_score(y, y_pred)
    print(f"准确率: {accuracy:.4f}")
    print("\n分类报告:")
    print(classification_report(y, y_pred, target_names=["负样本", "正样本(小具同学)"]))

    # 计算 ROC 曲线
    fpr, tpr, thresholds = roc_curve(y, y_proba)
    roc_auc = auc(fpr, tpr)
    print(f"ROC AUC: {roc_auc:.4f}")

    # 找到最优阈值（约登指数）
    optimal_idx = np.argmax(tpr - fpr)
    optimal_threshold = thresholds[optimal_idx]
    print(f"最优阈值 (约登指数): {optimal_threshold:.4f}")

    return classifier, scaler, optimal_threshold


def main(
    model_type: str = "mlp",
    pos_ratio: float = 1.0,
    max_neg: int = 0,
    n_augments: int = 5,
    neg_mix: dict | None = None,
    epochs: int = 20,
    batch_size: int = 256,
    learning_rate: float = 1e-3,
    device: str = "cpu",
    reuse_cache: bool = False,
    use_reverb: bool = True,
    use_far_field: bool = True,
    use_noise_mix: bool = True,
):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = FeatureCache(CACHE_DIR)
    rng = np.random.default_rng(42)

    counts = cache.counts() if reuse_cache else {}
    if counts:
        print("=== 复用特征缓存 (--reuse-cache) ===")
        print("  " + ", ".join(f"{k}={v}" for k, v in counts.items()))
    else:
        print("=== 音频格式转换 ===")
        convert_audio_files()

        print("\n=== 加载 embedding 模型 ===")
        extractor = EmbeddingExtractor(
            str(MODELS_DIR / "melspectrogram.onnx"),
            str(MODELS_DIR / "embedding_model.onnx"),
        )

        print("\n=== 正样本特征提取（含增强数据增强，流式落盘）===")
        print(f"  混响模拟: {'启用' if use_reverb else '禁用'}")
        print(f"  远场模拟: {'启用' if use_far_field else '禁用'}")
        print(f"  噪声混合: {'启用' if use_noise_mix else '禁用'}")
        counts["pos"] = extract_positives_to_cache_enhanced(
            cache,
            extractor,
            n_augments,
            rng,
            use_reverb=use_reverb,
            use_far_field=use_far_field,
            use_noise_mix=use_noise_mix,
        )

        # 超大源（ESC-50 / 普通话）先按预算算出目标窗口数，提取时够了就停
        big_targets: dict[str, int | None] = {"esc": None, "mandarin": None}
        if max_neg > 0:
            for key in big_targets:
                if neg_mix is not None:
                    total_w = sum(neg_mix.values()) or 1.0
                    big_targets[key] = int(round(max_neg * neg_mix[key] / total_w))
                else:
                    big_targets[key] = max_neg

        for key, (name, src_dir, allow_resample) in NEG_SOURCES.items():
            files = sorted(src_dir.glob("*.wav")) if src_dir.exists() else []
            print(f"\n=== 负样本-{name} 特征提取（流式落盘）===")
            # 普通话语料单条 5~9 分钟、窗口极多，用小分块让预算早停更及时
            chunk = 4 if key == "mandarin" else 16
            counts[key] = extract_source_to_cache(
                cache,
                extractor,
                key,
                files,
                name,
                allow_resample=allow_resample,
                target=big_targets.get(key),
                chunk=chunk,
                rng=rng,
            )
        cache.save_counts(counts)

    print(
        "\n提取完成: 正样本 {pos} | ".format(pos=counts.get("pos", 0))
        + " ".join(f"负样本-{NEG_SOURCES[k][0]} {counts.get(k, 0)}" for k in NEG_SOURCES)
    )

    features, labels, scaler = consolidate_to_memmap(cache, counts, max_neg, neg_mix, rng, pos_ratio)
    classifier, scaler, optimal_threshold = train_neural_classifier(
        features,
        labels,
        scaler,
        model_type=model_type,
        pos_ratio=pos_ratio,
        epochs=epochs,
        batch_size=batch_size,
        learning_rate=learning_rate,
        device=device,
        rng=rng,
    )

    # 保存模型（与标准版相同的文件名，方便统一评估）
    model_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}.pkl"
    classifier.save(model_path)
    print(f"\n模型已保存: {model_path}")

    # 保存元数据
    metadata = {
        "model_type": model_type,
        "optimal_threshold": float(optimal_threshold),
        "n_feature_frames": N_FEATURE_FRAMES,
        "feature_dim": FEATURE_DIM,
        "training_params": {
            "pos_ratio": pos_ratio,
            "max_neg": max_neg,
            "n_augments": n_augments,
            "epochs": epochs,
            "batch_size": batch_size,
            "learning_rate": learning_rate,
            "use_reverb": use_reverb,
            "use_far_field": use_far_field,
            "use_noise_mix": use_noise_mix,
        },
    }
    metadata_path = OUTPUT_DIR / f"xiaoju_wakeword_{model_type}_metadata.json"
    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, ensure_ascii=False, indent=2)
    print(f"元数据已保存: {metadata_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="训练增强版神经网络唤醒词分类器")
    parser.add_argument(
        "--model-type",
        type=str,
        default="mlp",
        choices=["mlp", "cnn1d"],
        help="模型类型: mlp (多层感知机) 或 cnn1d (1D-CNN)",
    )
    parser.add_argument(
        "--pos-ratio",
        type=float,
        default=1.0,
        help="正负样本物理平衡比例：负样本上限 = 正样本数 / pos_ratio。1.0=1:1（默认），0.5=1:2 负样本翻倍",
    )
    parser.add_argument(
        "--max-neg",
        type=int,
        default=0,
        help="负样本窗口总数上限。0=不限制，全量使用（默认 0）",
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
        help="四源负样本权重，顺序固定为 [自有:ESC:普通话:静音]，如 1:2:2:1。配合 --max-neg 定总量；缺省则四源全量混合",
    )
    parser.add_argument("--epochs", type=int, default=20, help="训练轮数（默认 20）")
    parser.add_argument("--batch-size", type=int, default=256, help="批次大小（默认 256）")
    parser.add_argument("--learning-rate", type=float, default=1e-3, help="学习率（默认 1e-3）")
    parser.add_argument("--device", type=str, default="cpu", choices=["cpu", "cuda"], help="训练设备")
    parser.add_argument(
        "--reuse-cache",
        action="store_true",
        help="复用 output/feature_cache/ 的已提取特征，跳过音频转换与特征提取（调参用；数据变更后勿用）",
    )
    parser.add_argument("--use-reverb", action="store_true", default=True, help="启用混响模拟")
    parser.add_argument("--no-reverb", action="store_true", help="禁用混响模拟")
    parser.add_argument("--use-far-field", action="store_true", default=True, help="启用远场模拟")
    parser.add_argument("--no-far-field", action="store_true", help="禁用远场模拟")
    parser.add_argument("--use-noise-mix", action="store_true", default=True, help="启用噪声混合")
    parser.add_argument("--no-noise-mix", action="store_true", help="禁用噪声混合")
    args = parser.parse_args()

    # 处理开关参数
    use_reverb = args.use_reverb and not args.no_reverb
    use_far_field = args.use_far_field and not args.no_far_field
    use_noise_mix = args.use_noise_mix and not args.no_noise_mix

    neg_mix = None
    if args.neg_mix:
        try:
            parts = [float(x) for x in args.neg_mix.split(":")]
        except ValueError:
            parser.error("--neg-mix 需为数字，如 1:4:2:1 (自有:ESC:普通话:静音)")
        if len(parts) != 4:
            parser.error("--neg-mix 需要四个用冒号分隔的数字，如 1:4:2:1 (自有:ESC:普通话:静音)")
        neg_mix = {"own": parts[0], "esc": parts[1], "mandarin": parts[2], "quiet": parts[3]}

    main(
        model_type=args.model_type,
        pos_ratio=args.pos_ratio,
        max_neg=args.max_neg,
        n_augments=args.n_augments,
        neg_mix=neg_mix,
        epochs=args.epochs,
        batch_size=args.batch_size,
        learning_rate=args.learning_rate,
        device=args.device,
        reuse_cache=args.reuse_cache,
        use_reverb=use_reverb,
        use_far_field=use_far_field,
        use_noise_mix=use_noise_mix,
    )
