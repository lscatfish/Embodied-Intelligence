"""颜色映射：中文（AI 输出/播报） ↔ 英文（VM 命令）。

六色 ZH↔EN 词汇表的唯一事实来源已下沉中立底座 `robot_protocol.colors`
（issue #678：constellation 键公式同在底座，颜色映射是其依赖的共享词汇表）；
本模块自其派生再导出，对外符号不变（vision 侧消费方 import 路径不动）。
"""

from __future__ import annotations

from robot_protocol.colors import (
    EN_TO_ZH,
    VALID_COLORS_ZH,
    ZH_TO_EN,
    to_en,
    to_zh,
)

__all__ = [
    "EN_TO_ZH",
    "VALID_COLORS_ZH",
    "ZH_TO_EN",
    "to_en",
    "to_zh",
]
