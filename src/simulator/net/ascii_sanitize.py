# SPDX-License-Identifier: Apache-2.0
"""仿真 TCP 服务端的 ERROR 回执命令回显消毒（issue #1096）。

robot_server / vision_server 共用：行解码用 ``errors="replace"`` 会把非 ASCII
字节变成 U+FFFD，原样拼进回执后 ``encode("ascii")`` 抛 UnicodeEncodeError、
异常逃逸致连接裸断无回执——回显先消毒再回。
"""

from __future__ import annotations


def sanitize_command_echo(command: str) -> str:
    """ERROR 回执的命令回显消毒：空命令回 EMPTY，非 ASCII 字母数字/_/- 一律 ?。

    与 tools/vm_smoke_server 的同名逻辑保持一致（该工具独立分发，不 import 本包）。
    """
    normalized = command.strip().upper()
    if not normalized:
        return "EMPTY"
    return "".join(ch if ch.isascii() and (ch.isalnum() or ch in "_-") else "?" for ch in normalized)
