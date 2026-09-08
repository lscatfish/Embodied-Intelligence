# SPDX-License-Identifier: Apache-2.0
"""九色 ZH↔EN 常量映射：全仓共享颜色词汇表的唯一事实来源（issue #678/#1812）。

中文是 AI 输出/播报的领域语言，英文是 VM 命令与跨层缝键（constellation/
补偿路由/样本落盘）的线路语言；本表由 agent（workspace 键公式）与 vision
（VM 命令/播报归一）共同消费，属纯常量 + 纯函数（ADR 0017 底座约束）。
唯一实现地在本模块，全仓消费方直连（原 `embodied_agent/vision/colors.py`
转发层已按 ADR 0017「不留 re-export」前例删除）。

#1812 九色分域：方块共九色（六色 30mm 顶面 + 青/粉/棕 28mm 顶面），托盘
槽位仍严格六色（青/粉/棕无槽位）。消费方按域取有序色表（BLOCK_COLORS_* /
TRAY_COLORS_*），托盘遍历一律用 TRAY_COLORS_*，不得随 ZH_TO_EN 扩成九色。
顶面边长规格在 `block_specs.block_edge_m` 单点实现，本模块只承载词表。
"""

from __future__ import annotations

ZH_TO_EN: dict[str, str] = {
    "红": "RED",
    "橙": "ORANGE",
    "黄": "YELLOW",
    "绿": "GREEN",
    "蓝": "BLUE",
    "紫": "PURPLE",
    "青": "CYAN",
    "粉": "PINK",
    "棕": "BROWN",
}

EN_TO_ZH: dict[str, str] = {en: zh for zh, en in ZH_TO_EN.items()}

VALID_COLORS_ZH: set[str] = set(ZH_TO_EN)

# 有序色表（#1812）：方块九色 / 托盘六色 / 块独占三色，消费方按域取表。
# BLOCK_COLORS_* 是全 9 色的展示与遍历序；TRAY_COLORS_* 是托盘槽位色
# （青/粉/棕无槽位）；BLOCK_ONLY_COLORS 为 TRAY_COLORS_EN 的补集（三色）。
BLOCK_COLORS_ZH: tuple[str, ...] = ("红", "橙", "黄", "绿", "蓝", "紫", "青", "粉", "棕")
BLOCK_COLORS_EN: tuple[str, ...] = tuple(ZH_TO_EN[zh] for zh in BLOCK_COLORS_ZH)
TRAY_COLORS_ZH: tuple[str, ...] = ("红", "橙", "黄", "绿", "蓝", "紫")
TRAY_COLORS_EN: tuple[str, ...] = tuple(ZH_TO_EN[zh] for zh in TRAY_COLORS_ZH)
BLOCK_ONLY_COLORS: tuple[str, ...] = tuple(ZH_TO_EN[zh] for zh in BLOCK_COLORS_ZH if zh not in TRAY_COLORS_ZH)


def _normalize_zh_alias(color: str) -> str:
    """归一化九色中文别名：接受“红”及自然表达“红色”，其他文本保持原样。"""
    color = color.strip()
    if color.endswith("色") and color[:-1] in ZH_TO_EN:
        return color[:-1]
    return color


def to_en(color: str) -> str:
    """颜色统一转英文大写（VM 命令用）。接受中文（红/红色）或英文（red/RED）。

    未知颜色原样返回大写形式，由 VM 侧判定为未知命令。
    """
    color = _normalize_zh_alias(color)
    if color in ZH_TO_EN:
        return ZH_TO_EN[color]
    return color.upper()


def to_zh(color: str) -> str:
    """颜色统一转中文（播报/日志用）。接受中文（红/红色）或英文。未知颜色原样返回。"""
    color = _normalize_zh_alias(color)
    if color in ZH_TO_EN:
        return color
    return EN_TO_ZH.get(color.upper(), color)
