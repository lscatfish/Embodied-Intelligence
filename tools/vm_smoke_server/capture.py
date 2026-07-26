"""拍照存图逻辑。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Sequence

MAX_CAPTURE_IMAGES = 50
_STUB_JPEG = bytes.fromhex("ffd8ffd9")


def capture_image(image_dir: Path, pool: Sequence[Path], pool_index: int) -> Path:
    """按真机命名规则生成一张新照片，并维护保存上限（删最旧）。"""
    image_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(now))
    suffix = int((now - int(now)) * 1_000_000) // 100
    path = image_dir / f"00_{stamp}{suffix:04d}.jpeg"
    while path.exists():
        suffix = (suffix + 1) % 10000
        path = image_dir / f"00_{stamp}{suffix:04d}.jpeg"
    if pool:
        path.write_bytes(pool[pool_index % len(pool)].read_bytes())
    else:
        path.write_bytes(_STUB_JPEG)
    images = sorted(image_dir.glob("00_*.jpeg"), key=lambda p: p.name)
    for old in images[:-MAX_CAPTURE_IMAGES]:
        old.unlink()
    return path
