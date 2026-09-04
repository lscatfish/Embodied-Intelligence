# SPDX-License-Identifier: Apache-2.0
"""本地高度来源命令解析测试（issue #1340 H6）。

只接受明确短语集合，不做模糊近义猜测；容错仅限首尾空白与标点。looks_like_
height_command 是 Orchestrator 播报「未识别」反馈的轻量意图闸门：含「高度」、
或「测量」与高度来源词（人工/视觉）共现即拦截；普通「测量」指令放行给大模型
（评审 P3-③ 收紧）。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.height.commands import (
    HEIGHT_COMMAND_KEYWORDS,
    HEIGHT_SOURCE_WORDS,
    MANUAL_PHRASES,
    MEASURE_WORD,
    MULTIVIEW_PHRASES,
    looks_like_height_command,
    parse_height_source_command,
)
from embodied_agent.agent.height.models import HeightSourceMode

# ─── 明确短语命中 ───


@pytest.mark.parametrize(
    ("text", "mode"),
    [
        ("使用人工高度", HeightSourceMode.MANUAL),
        ("切换到人工测量", HeightSourceMode.MANUAL),
        ("使用视觉高度", HeightSourceMode.MULTIVIEW),
        ("切换到视觉测量", HeightSourceMode.MULTIVIEW),
    ],
)
def test_exact_phrases_parse(text, mode):
    assert parse_height_source_command(text) == mode


def test_phrase_constants_are_the_single_source():
    # 短语集合常量与解析结果一致（测试/文档引用同一事实源）
    for phrase in MANUAL_PHRASES:
        assert parse_height_source_command(phrase) == HeightSourceMode.MANUAL
    for phrase in MULTIVIEW_PHRASES:
        assert parse_height_source_command(phrase) == HeightSourceMode.MULTIVIEW
    assert len(MANUAL_PHRASES) == 2
    assert len(MULTIVIEW_PHRASES) == 2
    # 两集合互不重叠
    assert MANUAL_PHRASES.isdisjoint(MULTIVIEW_PHRASES)


# ─── 首尾空白与标点容错（不拆词、不改内部） ───


@pytest.mark.parametrize("suffix", ["。", "！", "？", "，", "；", "．", "~", "…", " ", "　"])
def test_trailing_punctuation_tolerated(suffix):
    assert parse_height_source_command("使用人工高度" + suffix) == HeightSourceMode.MANUAL
    assert parse_height_source_command("切换到视觉测量" + suffix) == HeightSourceMode.MULTIVIEW


def test_leading_whitespace_tolerated():
    assert parse_height_source_command("  使用人工高度  ") == HeightSourceMode.MANUAL


def test_embedded_punctuation_not_tolerated():
    # 短语内部出现标点（非首尾修饰）不视为明确短语
    assert parse_height_source_command("使用，人工高度") is None
    assert parse_height_source_command("切换到、人工测量") is None


# ─── 近义 / 不完整 / 其他文本拒绝（返回 None，不做模糊猜测） ───


@pytest.mark.parametrize(
    "text",
    [
        "改用人工高度",
        "使用人工测量",
        "人工高度",
        "高度",
        "使用视觉测量",
        "切换到视觉高度",
        "请使用人工高度",
        "把高度切换到人工",
        "我要用人工高度",
        "use manual height",
        "使用人工高度吧",  # 加语气词也非明确短语
        "",
    ],
)
def test_near_synonym_and_incomplete_rejected(text):
    assert parse_height_source_command(text) is None


# ─── 高度命令意图闸门（looks_like） ───


def test_looks_like_detects_height_command_keywords():
    assert looks_like_height_command("使用人工高度")
    assert looks_like_height_command("切换到人工测量")  # 测量 + 来源词「人工」
    assert looks_like_height_command("改用人工高度")  # 未命中明确短语但含关键词
    assert looks_like_height_command("不完整的高度命令")


def test_measure_alone_is_not_height_command():
    # 普通「测量」指令（与高度来源无关）不算高度命令、放行给大模型（评审 P3-③ 收紧）
    assert not looks_like_height_command("测量一下")
    assert not looks_like_height_command("请测量")
    assert not looks_like_height_command("先测量再装配")
    assert looks_like_height_command("人工测量")  # 测量 + 来源词 → 拦截
    assert looks_like_height_command("视觉测量")


def test_looks_like_does_not_intercept_other_commands():
    assert not looks_like_height_command("开始装配")
    assert not looks_like_height_command("启动场景识别")
    assert not looks_like_height_command("复位")
    assert not looks_like_height_command("停止")
    assert not looks_like_height_command("")
    assert not looks_like_height_command("今天天气不错")


def test_keywords_constant_covers_both_phrase_families():
    # 「高度」命中即拦截；「测量」须与来源词（人工/视觉）共现——四个明确短语均被拦截
    assert "高度" in HEIGHT_COMMAND_KEYWORDS
    assert "人工" in HEIGHT_SOURCE_WORDS
    assert "视觉" in HEIGHT_SOURCE_WORDS
    assert MEASURE_WORD == "测量"
    for phrase in MANUAL_PHRASES | MULTIVIEW_PHRASES:
        assert looks_like_height_command(phrase)
