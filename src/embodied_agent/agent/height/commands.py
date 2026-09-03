# SPDX-License-Identifier: Apache-2.0
"""本地确定性高度来源命令解析（issue #1340 H6）。

只接受明确短语集合（不做模糊近义猜测、不调大模型）：

- 「使用人工高度」/「切换到人工测量」 → MANUAL
- 「使用视觉高度」/「切换到视觉测量」 → MULTIVIEW

``parse_height_source_command`` 是唯一解析入口（单一事实源）；短语集合常量
``MANUAL_PHRASES``/``MULTIVIEW_PHRASES`` 供测试与文档引用。容错仅限首尾空白与
标点（ASR/文字入口可能带句尾标点），短语内部不拆词、不近义扩展。

``looks_like_height_command`` 是轻量意图闸门：含「高度」，或「测量」与高度来源词
（人工/视觉）共现即视为一次高度命令尝试，供 Orchestrator 在未命中明确短语时播报
「未识别高度来源，当前设置保持不变」而非落入大模型自由解释（#1340 §五.3/7）。
普通「测量」指令（如「测量一下」，与高度来源无关）不算高度命令、放行给大模型
（评审 P3-③ 收紧，避免闸门误伤）。本模块纯函数、无 I/O、无状态。
"""

from __future__ import annotations

from embodied_agent.agent.height.models import HeightSourceMode

# 明确短语集合（唯一事实源；只做集合归属判断，不按顺序匹配）
MANUAL_PHRASES: frozenset[str] = frozenset({"使用人工高度", "切换到人工测量"})
MULTIVIEW_PHRASES: frozenset[str] = frozenset({"使用视觉高度", "切换到视觉测量"})

# 高度命令意图关键词：含「高度」即视为一次高度命令尝试（looks_like_height_command 用）。
# 「测量」单独出现（如「测量一下」）不算高度命令，须与高度来源词（人工/视觉）共现才拦截，
# 普通测量指令放行给大模型（评审 P3-③）。
HEIGHT_COMMAND_KEYWORDS: tuple[str, ...] = ("高度",)
HEIGHT_SOURCE_WORDS: tuple[str, ...] = ("人工", "视觉")
MEASURE_WORD = "测量"

# 首尾容错字符：全/半角空白 + 句末标点（ASR/文字入口常见的收尾修饰）
_TRIM_CHARS = " \t\r\n\f\v\u3000，。！？!?；;：:、~～…．."


def _normalize(text: str) -> str:
    """去首尾空白与标点（只容忍收尾修饰，不拆词不改内部）。"""
    return text.strip(_TRIM_CHARS)


def parse_height_source_command(text: str) -> HeightSourceMode | None:
    """解析明确高度来源短语；未命中（含近义/不完整/其他文本）返回 None。"""
    normalized = _normalize(text)
    if normalized in MANUAL_PHRASES:
        return HeightSourceMode.MANUAL
    if normalized in MULTIVIEW_PHRASES:
        return HeightSourceMode.MULTIVIEW
    return None


def looks_like_height_command(text: str) -> bool:
    """是否一次高度命令尝试：含「高度」，或「测量」与高度来源词（人工/视觉）共现即视为。

    普通「测量」指令（与高度来源无关）不拦截、放行给大模型（评审 P3-③）。
    """
    normalized = _normalize(text)
    if "高度" in normalized:
        return True
    return MEASURE_WORD in normalized and any(word in normalized for word in HEIGHT_SOURCE_WORDS)


__all__ = [
    "HEIGHT_COMMAND_KEYWORDS",
    "HEIGHT_SOURCE_WORDS",
    "MANUAL_PHRASES",
    "MEASURE_WORD",
    "MULTIVIEW_PHRASES",
    "looks_like_height_command",
    "parse_height_source_command",
]
