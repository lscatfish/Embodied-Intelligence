# SPDX-License-Identifier: Apache-2.0
"""Silero VAD wrapper."""

from __future__ import annotations

from pathlib import Path

import numpy as np

try:
    import onnxruntime as ort
except Exception:  # pragma: no cover - optional dependency
    ort = None


class SileroVAD:
    """Stateful Silero VAD running via ONNX Runtime.

    Adapted from the streaming VAD implementation in MiniMind-O.
    """

    def __init__(self, path: str | Path) -> None:
        if ort is None:
            raise RuntimeError("onnxruntime is required for SileroVAD")
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 4
        self.session = ort.InferenceSession(
            str(path),
            providers=["CPUExecutionProvider"],
            sess_options=opts,
        )
        self.h = np.zeros((2, 1, 64), dtype=np.float32)
        self.c = np.zeros((2, 1, 64), dtype=np.float32)

    def reset(self) -> None:
        self.h[:] = 0
        self.c[:] = 0

    def __call__(self, chunk: np.ndarray, sr: int = 16000) -> float:
        out, self.h, self.c = self.session.run(
            None,
            {
                "input": chunk.reshape(1, -1).astype(np.float32),
                "h": self.h,
                "c": self.c,
                "sr": np.array(sr, dtype="int64"),
            },
        )
        return float(out[0][0])
