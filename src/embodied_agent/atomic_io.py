"""崩溃安全的 JSON 落盘（issue #282）。

四个标定 store（放置校正、补偿经验、垂直度、Homography 目录）此前各自持有一份逐字
相同的私有 `_atomic_write`；本模块是它们唯一的实现来源。

落盘语义（现场断电/后端被杀时不留半截文件）：同目录临时文件 → flush → fsync →
`Path.replace` 原子替换 → finally 清理残留临时文件。同目录是必需的，跨文件系统
`replace` 不保证原子。

排版固定为 `ensure_ascii=False, indent=2, sort_keys=True` + 尾随换行，不可改：
标定层版本指纹对文件内容取 SHA-256，排版变化会让既有 Homography 层指纹全部漂移，
连带作废已采集的六自由度样本与补偿经验。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO
from uuid import uuid4


def _atomic_write(path: Path, write: Callable[[TextIO], None]) -> None:
    """同目录临时文件 → flush → fsync → replace 原子替换 → finally 清理残留。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, data: Any) -> None:
    """原子写 JSON。父目录按需创建；异常时不留半截目标文件。"""

    def _write(stream: TextIO) -> None:
        json.dump(data, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")

    _atomic_write(path, _write)


def write_text_atomic(path: Path, content: str) -> None:
    """原子写纯文本（.env 等非 JSON 现场文件，issue #309）；落盘语义同 write_json。"""
    _atomic_write(path, lambda stream: stream.write(content))


def write_json_verified(path: Path, data: Any, *, error_message: str) -> None:
    """原子写 JSON 后读回逐字比对，不一致抛 OSError。

    用于「写坏了必须当场知道」的现场配置（补偿经验、垂直度校正）：这类数据下一次
    放置就会被读取施加，静默损坏会直接作用到机械臂动作上。
    校验按解析后的对象比较，不比较字节，故排版差异不会误报。
    """
    write_json(path, data)
    restored = json.loads(path.read_text(encoding="utf-8"))
    if restored != data:
        raise OSError(error_message)


__all__ = ["write_json", "write_json_verified", "write_text_atomic"]
