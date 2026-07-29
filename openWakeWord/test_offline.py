"""
离线验证：用训练好的模型对 WAV 文件做检测，验证效果。

用法：
    uv run python test_offline.py [wav文件路径...]
    不传参数则测试 train_data/wav/ 下所有文件
"""

import pickle
import sys
from pathlib import Path

import numpy as np
import onnxruntime as ort
import scipy.io.wavfile

MODELS_DIR = Path(__file__).parent / "models"
OUTPUT_DIR = Path(__file__).parent / "output"
TRAIN_WAV_DIR = Path(__file__).parent / "train_data" / "wav"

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


def main():
    model_path = OUTPUT_DIR / "xiaoju_wakeword.pkl"
    if not model_path.exists():
        print("错误：请先运行 uv run python train_model.py")
        return

    with open(model_path, "rb") as f:
        data = pickle.load(f)
    clf = data["model"]

    extractor = EmbeddingExtractor(
        str(MODELS_DIR / "melspectrogram.onnx"),
        str(MODELS_DIR / "embedding_model.onnx"),
    )

    # 确定测试文件
    if len(sys.argv) > 1:
        wav_files = [Path(p) for p in sys.argv[1:]]
    else:
        wav_files = sorted(TRAIN_WAV_DIR.glob("*.wav"))

    print(f"{'文件':<45} {'最大置信度':>8}  {'判定':>6}")
    print("-" * 70)

    for wav_path in wav_files:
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

        verdict = "唤醒词" if max_prob >= 0.6 else "非唤醒词"
        print(f"  {wav_path.name:<43} {max_prob:>8.3f}  {verdict:>6}")


if __name__ == "__main__":
    main()
