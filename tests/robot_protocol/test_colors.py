# SPDX-License-Identifier: Apache-2.0
"""九色词汇表与方块顶面规格直测（#1812 唯一事实来源锁定）。

词汇/别名与 30/28 规格、六槽排除三色在 robot_protocol 层只锁这一次
（同一生产数学只锁一层，tests/AGENTS.md）；消费者只锁各自色域行为，
不再逐点复述九色词表。
"""

from __future__ import annotations

import pytest

from robot_protocol.block_specs import block_edge_m
from robot_protocol.colors import (
    BLOCK_COLORS_EN,
    BLOCK_COLORS_ZH,
    BLOCK_ONLY_COLORS,
    EN_TO_ZH,
    TRAY_COLORS_EN,
    TRAY_COLORS_ZH,
    ZH_TO_EN,
    to_en,
    to_zh,
)

_TRAY_ZH = ("红", "橙", "黄", "绿", "蓝", "紫")
_TRAY_EN = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")
_BLOCK_ONLY_ZH = ("青", "粉", "棕")
_BLOCK_ONLY_EN = ("CYAN", "PINK", "BROWN")


class TestVocabulary:
    def test_nine_block_colors_in_order(self):
        assert tuple(ZH_TO_EN) == _TRAY_ZH + _BLOCK_ONLY_ZH
        assert BLOCK_COLORS_ZH == _TRAY_ZH + _BLOCK_ONLY_ZH
        assert BLOCK_COLORS_EN == _TRAY_EN + _BLOCK_ONLY_EN
        assert len(BLOCK_COLORS_ZH) == len(BLOCK_COLORS_EN) == 9

    def test_tray_colors_remain_six(self):
        """托盘域严格六色：青/粉/棕不得混入槽色集合。"""
        assert TRAY_COLORS_ZH == _TRAY_ZH
        assert TRAY_COLORS_EN == _TRAY_EN
        assert set(TRAY_COLORS_EN) == set(_TRAY_EN)

    def test_block_only_complements_tray(self):
        """块独占三色 = 九色 − 托盘六色（英文补集关系）。"""
        assert BLOCK_ONLY_COLORS == _BLOCK_ONLY_EN
        assert set(BLOCK_COLORS_EN) == set(TRAY_COLORS_EN) | set(BLOCK_ONLY_COLORS)

    def test_reverse_and_valid_sets_cover_nine(self):
        assert EN_TO_ZH == {en: zh for zh, en in ZH_TO_EN.items()}
        assert len(EN_TO_ZH) == 9
        assert {zh: en for zh, en in ZH_TO_EN.items()} == {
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


class TestNormalize:
    """to_en / to_zh 公开行为：中文/中文别名/英文大小写均归一为同一键（#1812 新色含别名）。"""

    @pytest.mark.parametrize(
        ("alias", "en"),
        [
            ("青", "CYAN"),
            ("青色", "CYAN"),
            ("粉", "PINK"),
            ("粉色", "PINK"),
            ("棕", "BROWN"),
            ("棕色", "BROWN"),
            ("红", "RED"),
            ("红色", "RED"),
            ("cyan", "CYAN"),
            ("Pink", "PINK"),
            (" brown ", "BROWN"),
        ],
    )
    def test_to_en(self, alias, en):
        assert to_en(alias) == en

    @pytest.mark.parametrize(
        ("alias", "zh"),
        [
            ("青", "青"),
            ("青色", "青"),
            ("粉", "粉"),
            ("粉色", "粉"),
            ("棕", "棕"),
            ("棕色", "棕"),
            ("CYAN", "青"),
            ("pink", "粉"),
            ("BROWN", "棕"),
        ],
    )
    def test_to_zh(self, alias, zh):
        assert to_zh(alias) == zh

    def test_unknown_passthrough_uppercase(self):
        """未知颜色按既有公开行为：to_en 原样大写、to_zh 原样返回（VM 侧判定）。"""
        assert to_en("黑") == "黑"
        assert to_en("black") == "BLACK"
        assert to_zh("黑") == "黑"


class TestBlockSpecs:
    """block_edge_m：六色 0.030、青/粉/棕 0.028；未知颜色 ValueError。"""

    @pytest.mark.parametrize("color", TRAY_COLORS_EN)
    def test_tray_colors_30mm(self, color):
        assert block_edge_m(color) == pytest.approx(0.030)

    @pytest.mark.parametrize("color", BLOCK_ONLY_COLORS)
    def test_block_only_colors_28mm(self, color):
        assert block_edge_m(color) == pytest.approx(0.028)

    @pytest.mark.parametrize(
        "alias",
        ["红", "红色", "red", "RED", "青", "青色", "cyan", "粉", "粉色", "pink", "棕", "棕色", "brown"],
    )
    def test_aliases_normalized_to_same_spec(self, alias):
        """中文/中文别名/英文大小写经 colors 归一化后命中同一规格（public 行为）。"""
        assert block_edge_m(alias) == block_edge_m(to_en(alias))

    @pytest.mark.parametrize("color", ["黑", "BLACK", "white", "", "银"])
    def test_unknown_color_raises(self, color):
        with pytest.raises(ValueError, match="未知方块颜色"):
            block_edge_m(color)
