"""OptiX P0 探针。"""

import importlib
import os
from pathlib import Path

_CUDA_DLL_DIRECTORY = None
if os.name == "nt":
    cuda_path = os.environ.get("CUDA_PATH")
    if not cuda_path:
        raise ImportError("必须设置 CUDA_PATH，指向用于构建 wheel 的 CUDA Toolkit")
    cuda_root = Path(cuda_path)
    cuda_bin = cuda_root / "bin"
    if not cuda_bin.is_dir():
        raise ImportError(f"找不到 CUDA 运行时目录：{cuda_bin}")
    _CUDA_DLL_DIRECTORY = os.add_dll_directory(cuda_bin)

OptixProbeRenderer = importlib.import_module("optix_probe._native").OptixProbeRenderer

__all__ = ["OptixProbeRenderer"]
