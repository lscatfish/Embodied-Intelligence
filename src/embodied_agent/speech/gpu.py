"""GPU 状态查询（nvidia-smi 子进程，无第三方依赖）。

用于 ASR 卸载闸门：显存释放（cudaFree）会同步等待 GPU，必须在 GPU 空闲时
执行，否则会长时间持有 GIL 冻结整个语音进程（304s 卡死事故的根因）。
"""

from __future__ import annotations

import subprocess


def gpu_utilization_percent() -> int | None:
    """返回 GPU 利用率百分比（多卡取最大值）。查询失败返回 None。

    None 的语义由调用方决定（ASR 卸载闸门按"空闲"处理，保持旧行为）。
    """
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        values = [int(line.strip()) for line in result.stdout.splitlines() if line.strip().isdigit()]
        return max(values) if values else None
    except Exception:  # noqa: BLE001 - 无 nvidia-smi / 非 NVIDIA / 超时都按查询失败处理
        return None
