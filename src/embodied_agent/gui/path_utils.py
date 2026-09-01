# SPDX-License-Identifier: Apache-2.0
"""gui 路径安全工具：按名在目录内解析文件并做越界拒绝。

按名读文件必须做越界校验（issue #1064）：Windows 下 `\\` 是路径分隔符，
`..\\` 可逐级上跳；pathlib 拼接遇带盘符的绝对路径会整体重置。本函数把
「目录内按名解析 + 越界拒绝」收敛为唯一实现，日志读取（logs/reader.py）
与 /api/images/{filename}（api/media.py）共同消费，不各自手抄。
"""

from __future__ import annotations

from pathlib import Path


def resolve_within(base_dir: str | Path, name: str) -> Path | None:
    """把 name 解析为 base_dir 下的绝对路径；越界（`..` 上跳或绝对路径注入）返回 None。

    - 越界返回 None，由调用方按自身语义处理（日志读取跳过、图片端点回 404）；
    - 不把越界事实当异常抛出，避免向调用方/响应泄露路径信息。
    """
    base = Path(base_dir).resolve()
    target = (base / name).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target
