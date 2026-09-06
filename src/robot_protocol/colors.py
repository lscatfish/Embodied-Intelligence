# SPDX-License-Identifier: Apache-2.0
"""九色 ZH↔EN 常量映射：全仓共享颜色词汇表的唯一事实来源（issue #678/#1332）。

中文是 AI 输出/播报的领域语言，英文是 VM 命令与跨层缝键（constellation/
补偿路由/样本落盘）的线路语言；本表由 agent（workspace 键公式）与 vision
（VM 命令/播报归一）共同消费，属纯常量 + 纯函数（ADR 0017 底座约束）。
唯一实现地在本模块，全仓消费方直连（原 `embodied_agent/vision/colors.py`
转发层已按 ADR 0017「不留 re-export」前例删除）。

红/橙/黄/绿/蓝/紫为旧六色；青/粉/棕为总决赛新增三色（顶面规格 28mm，
规格表见本包 `block_specs`，issue #1332 / ADR 0029）。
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

# 青/粉/棕只进物块候选（#1333 九色分工）：三色 28mm 块不对应任何托盘槽。本常量是
# 块专色集合唯一事实源（observation.models.TRAY_SLOT_COLORS 与
# tray_profile.models._TRAY_COLORS 均经它派生），消费方不得另写字面量。
BLOCK_ONLY_COLORS: frozenset[str] = frozenset({"CYAN", "PINK", "BROWN"})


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
