# SPDX-License-Identifier: Apache-2.0
"""拍照存图逻辑。"""

from __future__ import annotations

import time
from functools import cache
from pathlib import Path
from typing import Sequence

MAX_CAPTURE_IMAGES = 50

# 空池占位图：真实可解码的 JPEG（320×240 灰底 "EMPTY POOL" 字样）。
# 历史 stub 是 4 字节 ffd8ffd9 空壳（只有 SOI+EOI），任何解码器都打不开——
# 多模态大模型收到这种"照片"直接报 Channel Error，排查困难。
_STUB_JPEG_PATH = Path(__file__).parent / "assets" / "empty_pool.jpg"


@cache
def _stub_jpeg() -> bytes:
    """空池占位图字节，首次空池 CAPTURE 时惰性读取并缓存。

    不在模块加载时读盘：资源缺失不应让 import 即崩（曾导致 4 个测试 collection 失败），
    只在真正需要占位图时才抛 FileNotFoundError。
    """
    return _STUB_JPEG_PATH.read_bytes()


def write_capture_image(image_dir: Path, data: bytes) -> Path:
    """按真机命名规则生成一张新照片写入 data，并维护保存上限（删最旧）。"""
    image_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(now))
    suffix = int((now - int(now)) * 1_000_000) // 100
    path = image_dir / f"00_{stamp}{suffix:04d}.jpeg"
    while path.exists():
        suffix = (suffix + 1) % 10000
        path = image_dir / f"00_{stamp}{suffix:04d}.jpeg"
    path.write_bytes(data)
    images = sorted(image_dir.glob("00_*.jpeg"), key=lambda p: p.name)
    for old in images[:-MAX_CAPTURE_IMAGES]:
        old.unlink()
    return path


def capture_image(image_dir: Path, pool: Sequence[Path], pool_index: int) -> Path:
    """向后兼容：从池取字节（空池用占位图），委托 write_capture_image。"""
    if pool:
        data = pool[pool_index % len(pool)].read_bytes()
    else:
        data = _stub_jpeg()
    return write_capture_image(image_dir, data)
