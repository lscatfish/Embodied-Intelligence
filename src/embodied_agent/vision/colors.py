"""颜色映射：中文（AI 输出/播报） ↔ 英文（VM 命令）。"""

from __future__ import annotations

ZH_TO_EN: dict[str, str] = {
    "红": "RED",
    "橙": "ORANGE",
    "黄": "YELLOW",
    "绿": "GREEN",
    "蓝": "BLUE",
    "紫": "PURPLE",
}

EN_TO_ZH: dict[str, str] = {en: zh for zh, en in ZH_TO_EN.items()}

VALID_COLORS_ZH: set[str] = set(ZH_TO_EN)


def to_en(color: str) -> str:
    """颜色统一转英文大写（VM 命令用）。接受中文（红）或英文（red/RED）。

    未知颜色原样返回大写形式，由 VM 侧判定为未知命令。
    """
    color = color.strip()
    if color in ZH_TO_EN:
        return ZH_TO_EN[color]
    return color.upper()


def to_zh(color: str) -> str:
    """颜色统一转中文（播报/日志用）。接受中文或英文。未知颜色原样返回。"""
    color = color.strip()
    if color in ZH_TO_EN:
        return color
    return EN_TO_ZH.get(color.upper(), color)
