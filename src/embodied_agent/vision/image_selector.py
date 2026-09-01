# SPDX-License-Identifier: Apache-2.0
"""拍照图片目录最新图选择原语（唯一实现，issue #1029）。

VM/OpenCV 双后端共享：CAPTURE 拍照后从 image_dir 取最新 00_*.jpeg / 00_*.jpg
（文件名倒序 = 时间戳倒序）。VM 存图命名规则变化只改本函数一处，
两个调用方各自的语义包装（"" 轮询中间态 / FileNotFoundError 终止态）不变。
"""

from __future__ import annotations

from pathlib import Path


def latest_capture_image(image_dir: str | Path) -> Path | None:
    """目录中最新的 00_*.jpeg / 00_*.jpg（文件名倒序 = 时间戳倒序）。

    无匹配文件（含目录不存在）返回 None；调用方按自身语义把 None 映射为
    轮询中间态 "" 或终止态异常。
    """
    images = sorted(
        [*Path(image_dir).glob("00_*.jpeg"), *Path(image_dir).glob("00_*.jpg")],
        key=lambda p: p.name,
        reverse=True,
    )
    return images[0] if images else None
