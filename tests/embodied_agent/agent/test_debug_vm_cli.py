# SPDX-License-Identifier: Apache-2.0
"""embodied-agent debug vm CLI helper 测试（issue #21）。"""

from __future__ import annotations

import pytest

from embodied_agent.cli import _CAPTURE_SCENE_MAP, _convert_moves


class TestCaptureSceneMap:
    def test_taskcard1_maps_to_scene_obs(self):
        assert _CAPTURE_SCENE_MAP["taskcard1"] == "scene_obs"

    def test_taskcard2_maps_to_task_card_obs(self):
        assert _CAPTURE_SCENE_MAP["taskcard2"] == "task_card_obs"


class TestConvertMoves:
    def test_chinese_colors(self):
        assert _convert_moves(("黄:红", "绿:蓝")) == ["YELLOW:RED", "GREEN:BLUE"]

    def test_english_colors_normalized(self):
        assert _convert_moves(("yellow:red",)) == ["YELLOW:RED"]

    def test_mixed_and_whitespace(self):
        assert _convert_moves((" 黄 : RED ",)) == ["YELLOW:RED"]

    def test_bad_format_exits(self):
        with pytest.raises(SystemExit, match="--move 格式错误"):
            _convert_moves(("黄-红",))
        with pytest.raises(SystemExit, match="--move 格式错误"):
            _convert_moves(("黄:红:蓝",))
        with pytest.raises(SystemExit, match="--move 格式错误"):
            _convert_moves(("黄:",))
