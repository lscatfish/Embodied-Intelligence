# SPDX-License-Identifier: Apache-2.0
"""台面对象英文缝键公式：kind 前缀表 + 键生产与反向解析（issue #678）。

"T_RED" 式英文缝键是建图内存键与 constellation/补偿路由/样本落盘的跨层契约
（issue #390）。公式原属 agent/workspace.py 私有（`_KIND_PREFIX` +
`WorkspaceObject.constellation_key`），calibration 侧 board_observation/
compensation_session 为消费它被迫反向依赖 agent——按依赖方向规则（规范 §6，
下层禁止 import 上层）下沉到底座。纯常量 + 纯函数（ADR 0017）。
"""

from __future__ import annotations

from robot_protocol.colors import to_en, to_zh

# kind → 键前缀：block=B（方块）、tray=T（托盘槽位）
_KIND_PREFIX = {"block": "B", "tray": "T"}

TRAY_KEY_PREFIX = _KIND_PREFIX["tray"] + "_"


def constellation_key(kind: str, color: str) -> str:
    """生产英文缝键（"T_RED" 式）：建图内存键与 constellation/补偿路由/样本落盘
    跨层契约的唯一生产者（issue #390）。

    颜色经 to_en 归一（中/英输入均可，输出逐位稳定）；中文只留在展示/语音层。
    """
    return f"{_KIND_PREFIX[kind]}_{to_en(color)}"


def tray_color_zh_from_key(key: str) -> str:
    """托盘槽键（"T_RED"）→ 中文颜色（"红"）：board_follow 反查建图先验用。

    与 constellation_key("tray", ...) 互为逆运算（英文色经 to_zh 归一回中文领域语言）。
    """
    return to_zh(key.removeprefix(TRAY_KEY_PREFIX))
