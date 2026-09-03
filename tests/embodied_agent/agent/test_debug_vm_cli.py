# SPDX-License-Identifier: Apache-2.0
"""embodied-agent debug vm CLI helper 测试（issue #21，采图链路）。"""

from __future__ import annotations

from embodied_agent.cli import _CAPTURE_SCENE_MAP


class TestCaptureSceneMap:
    def test_taskcard1_maps_to_scene_obs(self):
        assert _CAPTURE_SCENE_MAP["taskcard1"] == "scene_obs"

    def test_taskcard2_maps_to_task_card_obs(self):
        assert _CAPTURE_SCENE_MAP["taskcard2"] == "task_card_obs"
