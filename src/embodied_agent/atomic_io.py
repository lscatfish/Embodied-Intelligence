# SPDX-License-Identifier: Apache-2.0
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


# ─── 会话恢复标记三件套（issue #399 收编，全库唯一实现地） ───
#
# 各标定 store 的「带 schema_version 的原子 JSON marker」此前各自逐字重复实现。
# 版本不匹配语义不一致是有意的、参数化保留，统一接口但不统一行为：
# - discard_stale=False（放置校正/垂直度）：抛 ValueError——标记损坏须当场暴露；
# - discard_stale=True（放置补偿）：作废删文件返回 None——旧 schema 会话不能续写到
#   新经验语义（行为锁：test_compensation_store.py::test_legacy_v1_session_marker_discarded）。


def write_session_marker(path: Path, session: dict[str, Any], *, schema_version: int) -> None:
    """原子写会话恢复标记；仅用于重启后提示人工恢复，不自动续跑。"""
    write_json(path, {"schema_version": schema_version, "session": dict(session)})


def read_session_marker(
    path: Path,
    *,
    schema_version: int,
    error_message: str,
    discard_stale: bool = False,
) -> dict[str, Any] | None:
    """读会话恢复标记：不存在/作废返回 None；版本不匹配按 discard_stale 二语义处理。"""
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("schema_version") != schema_version:
        if discard_stale:
            path.unlink(missing_ok=True)
            return None
        raise ValueError(error_message)
    if not isinstance(data.get("session"), dict):
        raise ValueError(error_message)
    return dict(data["session"])


def clear_session_marker(path: Path) -> None:
    """显式清除会话恢复标记（会话安全结束后调用）。"""
    path.unlink(missing_ok=True)


__all__ = [
    "clear_session_marker",
    "read_session_marker",
    "write_json",
    "write_json_verified",
    "write_session_marker",
    "write_text_atomic",
]
